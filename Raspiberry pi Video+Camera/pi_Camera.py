#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Raspberry Pi 5 duplex voice + CSI camera (same process) + local text WebSocket

- Audio IN: USB microphone @48kHz mono via PyAudio -> resample to 16k PCM16 -> append_audio()
- Audio OUT: handled by your existing B64PCMPlayer (24k from model -> play to BT/Pulse)
- Video IN: Picamera2 -> JPEG -> base64 -> append_video() (runs in a thread in the same process)
- Dialogue text broadcast: local WebSocket (ws://localhost:5678/dialogue) for ASR/AI text
- API key: inline in code (change to your key). You can later switch to env var if you prefer.

Notes:
- All comments and print/log messages are English-only to avoid locale issues.
- Keeps your 20ms audio frame length and server-VAD flow (since you reported speech duplex is ideal).
- Adds a compatibility shim for B64PCMPlayer (cancel_play vs. cancel_playing).
"""

import asyncio
import base64
import contextlib
import io
import json
import os
import signal
import sys
import threading
import time

import pyaudio

# DashScope / Qwen Omni realtime
import dashscope
from dashscope.audio.qwen_omni import (
    OmniRealtimeConversation,
    OmniRealtimeCallback,
    MultiModality,
    AudioFormat,
)

from B64PCMPlayer import B64PCMPlayer  # your existing player

# Optional high-quality resampler "soxr" (fallback to audioop if not available)
_USE_SOXR = False
try:
    import soxr  # pip install soxr
    _USE_SOXR = True
except Exception:
    _USE_SOXR = False

import audioop  # stdlib fallback resampler
import numpy as np  # only used when soxr is available

# CSI camera
from picamera2 import Picamera2
from libcamera import Transform
from PIL import Image

# Local dialogue WebSocket
import websockets

# ===== Runtime constants =====
VOICE_NAME = "Chelsie"

# Inline API key (replace with your own)
DASHSCOPE_API_KEY = ""

# ===== Globals =====
pya = None
mic_stream = None
b64_player = None
conversation = None

# For local dialogue WebSocket (text only)
dialogue_clients = set()
dialogue_queue = asyncio.Queue()

# ===================== Local Dialogue WebSocket =====================
def start_dialogue_ws_server():
    async def handler(websocket, path):
        # This server is broadcast-only; we don't expect messages from clients.
        dialogue_clients.add(websocket)
        try:
            async for _ in websocket:
                pass
        finally:
            dialogue_clients.discard(websocket)

    async def broadcaster():
        # Fan-out queue messages to all connected clients
        while True:
            msg = await dialogue_queue.get()
            dead = []
            for ws in list(dialogue_clients):
                if ws.open:
                    try:
                        await ws.send(msg)
                    except Exception:
                        dead.append(ws)
                else:
                    dead.append(ws)
            for ws in dead:
                with contextlib.suppress(Exception):
                    dialogue_clients.discard(ws)

    async def main():
        async with websockets.serve(handler, "localhost", 5678, ping_interval=None):
            print("[WS-Dialogue] ws://localhost:5678/dialogue")
            asyncio.create_task(broadcaster())
            await asyncio.Future()  # never returns

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()

def push_dialogue(role: str, text: str):
    """role: 'user' or 'ai'; text: cumulative text"""
    try:
        dialogue_queue.put_nowait(json.dumps({'type': role, 'text': text}))
    except Exception as e:
        print(f"[WS-Dialogue] push error: {e}")

# ===================== API Key init =====================
def init_dashscope_api_key():
    dashscope.api_key = DASHSCOPE_API_KEY
    print("[INFO] Using inline DashScope API key")

# ===================== Resampler =====================
class AudioResampler:
    """Online resampler 48k -> 16k PCM16 mono."""
    def __init__(self, in_rate=48000, out_rate=16000, channels=1, width=2):
        self.in_rate = in_rate
        self.out_rate = out_rate
        self.channels = channels
        self.width = width
        self._state = None  # audioop.ratecv state for continuity

    def process(self, in_bytes: bytes) -> bytes:
        if not in_bytes:
            return b''
        if _USE_SOXR:
            x = np.frombuffer(in_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            y = soxr.resample(x, self.in_rate, self.out_rate, quality='HQ')
            return (y.clip(-1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        out, self._state = audioop.ratecv(in_bytes, self.width, self.channels,
                                          self.in_rate, self.out_rate, self._state)
        return out

# ===================== Realtime callback =====================
class MyCallback(OmniRealtimeCallback):
    def __init__(self, mic_rate=48000):
        super().__init__()
        self.asr_text = ""   # ASR cumulative text
        self.ai_text = ""    # AI cumulative text
        self.mic_rate = mic_rate
        self.resampler = AudioResampler(in_rate=mic_rate, out_rate=16000, channels=1, width=2)

    def _cancel_player_if_any(self):
        """Compatibility shim: support both cancel_play and cancel_playing function names."""
        global b64_player
        if not b64_player:
            return
        # Prefer cancel_play if present
        if hasattr(b64_player, "cancel_play"):
            try:
                b64_player.cancel_play()
                return
            except Exception:
                pass
        # Fallback to cancel_playing if present
        if hasattr(b64_player, "cancel_playing"):
            try:
                b64_player.cancel_playing()
                return
            except Exception:
                pass
        # Otherwise just try to stop_play or clear queue if you have a method for that
        if hasattr(b64_player, "stop_play"):
            with contextlib.suppress(Exception):
                b64_player.stop_play()

    def on_open(self) -> None:
        """Initialize microphone and audio output when websocket opens."""
        global pya, mic_stream, b64_player
        print('[WS] connection opened, init microphone (48kHz mono)')
        pya = pyaudio.PyAudio()

        # Optional: choose input mic by index via env var PI_USB_MIC_INDEX
        input_device_index = None
        with contextlib.suppress(Exception):
            idx_env = os.environ.get("PI_USB_MIC_INDEX")
            if idx_env:
                input_device_index = int(idx_env)

        mic_stream = pya.open(format=pyaudio.paInt16,
                              channels=1,
                              rate=self.mic_rate,
                              input=True,
                              frames_per_buffer=int(self.mic_rate * 0.02),  # 20 ms @ 48k = 960 frames
                              input_device_index=input_device_index)
        b64_player = B64PCMPlayer(pya, sample_rate=24000)  # your existing player
        print("[Audio] microphone ready, player ready")

    def on_close(self, close_status_code, close_msg) -> None:
        print(f'[WS] closed: code={close_status_code}, msg={close_msg}')
        # Keep simple: exit process if the server closes. You can change to auto-reconnect if needed.
        sys.exit(0)

    def on_event(self, response: dict) -> None:
        """Handle server-side events uniformly."""
        try:
            global conversation, b64_player
            rtype = response.get('type', '')

            # ASR partial transcript (delta)
            if rtype == 'response.audio_transcript.delta':
                delta = response.get('delta', '')
                if delta:
                    self.asr_text += delta
                    push_dialogue('user', self.asr_text)
                    print(f"[ASR][delta] {delta}")

            # ASR utterance completed
            if rtype == 'conversation.item.input_audio_transcription.completed':
                final_text = response.get('transcript', '')
                self.asr_text = final_text
                push_dialogue('user', final_text)
                print(f"[ASR][final] {final_text}")

            # AI text delta
            if rtype == 'response.text.delta':
                delta = response.get('delta', '')
                if delta:
                    self.ai_text += delta
                    push_dialogue('ai', self.ai_text)
                    print(f"[AI][delta] {delta}")

            # AI text final
            if rtype == 'response.text.completed' and 'text' in response:
                final_ai = response.get('text', '')
                self.ai_text = final_ai
                push_dialogue('ai', final_ai)
                print(f"[AI][final] {final_ai}")

            # AI audio delta (base64 PCM 24k)
            if rtype == 'response.audio.delta':
                recv_audio_b64 = response.get('delta', '')
                if recv_audio_b64:
                    b64_player.add_data(recv_audio_b64)

            # Server VAD says human speech started -> cancel TTS playback immediately (barge-in)
            if rtype == 'input_audio_buffer.speech_started':
                print('====== VAD Speech Start (barge-in) ======')
                self._cancel_player_if_any()

            # Response (turn) done
            if rtype == 'response.done':
                print('====== RESPONSE DONE ======')
                with contextlib.suppress(Exception):
                    print('[Metric] response: {}, first text delay: {}, first audio delay: {}'.format(
                        conversation.get_last_response_id(),
                        conversation.get_last_first_text_delay(),
                        conversation.get_last_first_audio_delay(),
                    ))

        except Exception as e:
            print(f'[CallbackError] {e}')
            return

# ===================== CSI camera loop (same process, background thread) =====================
class PiCameraLoop:
    def __init__(self, width=640, height=480, fps=4, vflip=False, hflip=False, jpeg_q=80):
        """
        Capture frames with Picamera2, encode as JPEG, base64-encode, and append_video().
        Runs in a thread but in the same process as the mic/audio logic.
        """
        self.picam2 = Picamera2()
        t = Transform(vflip=vflip, hflip=hflip)
        # Force RGB888 to avoid RGBA->JPEG errors on PIL
        self.picam2.configure(self.picam2.create_preview_configuration(
            main={"size": (width, height), "format": "RGB888"},
            transform=t
        ))
        self.picam2.start()
        self.jpeg_q = int(jpeg_q)
        self.interval = 1.0 / max(1, int(fps))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=1.0)
        with contextlib.suppress(Exception):
            self.picam2.stop()

    def _loop(self):
        global conversation
        print("[Camera] CSI camera loop started.")
        while not self._stop.is_set():
            try:
                # numpy array -> PIL Image -> RGB -> encode JPEG
                arr = self.picam2.capture_array("main")
                img = Image.fromarray(arr).convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=self.jpeg_q, optimize=True)
                jpeg_bytes = buf.getvalue()
                jpeg_b64 = base64.b64encode(jpeg_bytes).decode('ascii')
                if conversation:
                    conversation.append_video(jpeg_b64)
            except Exception as e:
                print(f"[Camera] capture error: {e}")
            time.sleep(self.interval)

# ===================== Main =====================
def main():
    init_dashscope_api_key()
    start_dialogue_ws_server()

    print('[Init] Starting...')
    os.makedirs('data', exist_ok=True)
    record_pcm_file = open('data/record_16khz.pcm', 'wb')

    # Build conversation & connect
    callback = MyCallback(mic_rate=48000)
    global conversation
    conversation = OmniRealtimeConversation(
        model='qwen-omni-turbo-realtime-latest',
        callback=callback,
    )
    conversation.connect()
    conversation.update_session(
        output_modalities=[MultiModality.AUDIO, MultiModality.TEXT],
        voice=VOICE_NAME,
        input_audio_format=AudioFormat.PCM_16000HZ_MONO_16BIT,
        output_audio_format=AudioFormat.PCM_24000HZ_MONO_16BIT,
        enable_input_audio_transcription=True,
        input_audio_transcription_model='gummy-realtime-v1',
        enable_turn_detection=True,
        turn_detection_type='server_vad',
        # Keep the system instruction English-only to avoid encoding surprises.
        system_prompt="You are a kind and warm companion for children. Speak concisely and clearly.",
    )

    # Start CSI camera thread (same process)
    cam = PiCameraLoop(width=640, height=480, fps=4, vflip=False, hflip=False, jpeg_q=80)
    cam.start()

    def signal_handler(sig, frame):
        print('[SIGINT] Stopping ...')
        with contextlib.suppress(Exception):
            conversation.close()
        if b64_player:
            with contextlib.suppress(Exception):
                # Your B64PCMPlayer typically exposes shutdown(); if not present, ignore
                if hasattr(b64_player, "shutdown"):
                    b64_player.shutdown()
                elif hasattr(b64_player, "stop_play"):
                    b64_player.stop_play()
        cam.stop()
        print('[Exit] Stopped.')
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    print("[Run] Press 'Ctrl+C' to stop conversation...")

    # Audio main loop: read every 20ms -> resample to 16k -> send to model
    while True:
        if mic_stream:
            try:
                audio_48k = mic_stream.read(int(48000 * 0.02), exception_on_overflow=False)  # 20 ms, 960 frames @ 48k
            except Exception as e:
                print(f"[Mic] read error: {e}")
                time.sleep(0.01)
                continue

            audio_16k = callback.resampler.process(audio_48k)
            if audio_16k:
                with contextlib.suppress(Exception):
                    record_pcm_file.write(audio_16k)
                audio_b64 = base64.b64encode(audio_16k).decode('ascii')
                conversation.append_audio(audio_b64)
        else:
            time.sleep(0.01)

if __name__ == '__main__':
    main()
