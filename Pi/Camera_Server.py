#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Raspberry Pi 5 multimodal realtime client
- Starts rpicam-vid (H.264 over TCP) automatically
- Decodes the H.264 stream (PyAV), optional on-device preview, JPEG uplink to model
- Captures USB microphone at 48kHz, resamples to 16kHz (soxr), streams to model
- Plays model TTS audio (B64PCMPlayer)
- Minimal, clear English comments and logs
Hotkeys:
  Preview ON:  [p] close preview, [s] snapshot, [Esc] close preview
  Preview OFF: [o] open preview (from terminal), [s] snapshot latest frame
"""

import os
import sys
import time
import json
import base64
import signal
import shutil
import select
import tty
import termios
import threading
import contextlib
import asyncio
import subprocess

import numpy as np
import pyaudio
import soxr
import websockets
import dashscope
from dashscope.audio.qwen_omni import OmniRealtimeConversation, OmniRealtimeCallback, MultiModality, AudioFormat

from B64PCMPlayer import B64PCMPlayer

# ===================== Configuration =====================

VOICE = "Chelsie"

# rpicam-vid TCP address (loopback is safest)
RPICAM_TCP_HOST = "127.0.0.1"
RPICAM_TCP_PORT = 8888
RPICAM_TCP_URL = f"tcp://{RPICAM_TCP_HOST}:{RPICAM_TCP_PORT}"

# Start rpicam-vid with hardware H.264 encoder and short GOP (faster lock)
RPICAM_CMD = [
    "rpicam-vid",
    "-n", "-t", "0", "--inline", "--listen",
    "--codec", "h264",
    "--width", "960", "--height", "540",
    "--framerate", "25",
    "--bitrate", "2000000",      # 2 Mbps
    "--intra", "15",             # GOP length ~ 15 (lower latency, better recovery)
    "--denoise", "off",
    "-o", f"tcp://{RPICAM_TCP_HOST}:{RPICAM_TCP_PORT}",
]

SHOW_PREVIEW = True              # Initial local preview window
PREVIEW_WIN = "CSI Camera Preview"
TARGET_UPSTREAM_FPS = 8.0        # Limit model video uplink rate (fps)
MAX_JPEG_BYTES = 60 * 1024       # Keep well below typical 256 KB WS frame limits

# Audio capture / resample
MIC_RATE = 48000                 # USB mic commonly runs at 48 kHz
TARGET_RATE = 16000              # Model requires 16 kHz
MIC_CHANNELS = 1
MIC_DEVICE_INDEX = 0             # Set to your USB mic index if needed
AUDIO_READ_SAMPLES = 3200        # ~66 ms hop (smaller blocks reduce underrun risk)

# Snapshot folder
SNAPSHOT_DIR = "snapshots"

# ===================== Globals =====================

pya = None
mic_stream = None
b64_player = None
conversation = None

stop_event = threading.Event()
preview_enabled = SHOW_PREVIEW

rpicam_proc = None               # rpicam-vid child process (owned by this program)

# Keep the latest decoded frame (BGR) for snapshot/uplink when preview is off
_last_frame = None
_last_frame_lock = threading.Lock()

# Share last encoded JPEG (base64) with the main loop for model uplink
class ThreadSafeImageB64:
    def __init__(self):
        self._lock = threading.Lock()
        self._image = None
    def get(self):
        with self._lock:
            img = self._image
            self._image = None
            return img
    def set(self, image):
        with self._lock:
            self._image = image

latest_image = ThreadSafeImageB64()

# ===================== Optional dialogue WS (unchanged behavior) =====================

dialogue_clients = set()
dialogue_queue = asyncio.Queue()

def start_dialogue_ws_server():
    async def handler(ws):
        dialogue_clients.add(ws)
        try:
            async for _ in ws:
                pass
        finally:
            dialogue_clients.remove(ws)

    async def broadcaster():
        while True:
            msg = await dialogue_queue.get()
            for ws in list(dialogue_clients):
                if ws.open:
                    try:
                        await ws.send(msg)
                    except:
                        dialogue_clients.discard(ws)

    async def main():
        async with websockets.serve(handler, "localhost", 5678, ping_interval=None):
            print("WS dialogue @ ws://localhost:5678/dialogue")
            asyncio.create_task(broadcaster())
            await asyncio.Future()

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()

def push_dialogue(role: str, text: str):
    try:
        dialogue_queue.put_nowait(json.dumps({"type": role, "text": text}))
    except Exception as e:
        print(f"[dialogue] push failed: {e}")

# ===================== DashScope API key =====================

def init_dashscope_api_key():
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if key:
        dashscope.api_key = key
    else:
        # Use env var in production; this fallback is only for quick local test
        dashscope.api_key = ""

# ===================== rpicam-vid lifecycle =====================

def start_rpicam_if_needed(startup_sleep: float = 1.5):
    """Start rpicam-vid once (owned by this program). Avoid probing the TCP port here."""
    global rpicam_proc

    if rpicam_proc is not None and rpicam_proc.poll() is None:
        print(f"[rpicam] already running (pid={rpicam_proc.pid})")
        return

    if not shutil.which("rpicam-vid"):
        raise RuntimeError("rpicam-vid not found. Install: sudo apt install -y libcamera-apps")

    print("[rpicam] starting rpicam-vid ...")
    log_path = os.path.join(os.getcwd(), "rpicam.log")
    logf = open(log_path, "ab", buffering=0)
    rpicam_proc = subprocess.Popen(
        RPICAM_CMD,
        stdout=logf,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,  # new session for clean SIGTERM on exit
    )

    time.sleep(startup_sleep)  # allow camera/encoder init
    if rpicam_proc.poll() is not None:
        print(f"[rpicam] failed (exit={rpicam_proc.returncode}); see log: {log_path}")
    else:
        print(f"[rpicam] up (pid={rpicam_proc.pid}, log={log_path})")

def stop_rpicam_if_started():
    """Terminate rpicam-vid if we started it."""
    global rpicam_proc
    if rpicam_proc and rpicam_proc.poll() is None:
        try:
            os.killpg(os.getpgid(rpicam_proc.pid), signal.SIGTERM)
            print("[rpicam] SIGTERM sent")
        except Exception:
            pass

def watchdog_rpicam(interval: float = 2.0):
    """Simple watchdog: restart rpicam-vid if the owned process dies."""
    def _run():
        global rpicam_proc
        while not stop_event.is_set():
            try:
                if rpicam_proc is not None and rpicam_proc.poll() is not None:
                    print("[rpicam] detected exit; restarting ...")
                    try:
                        start_rpicam_if_needed()
                    except Exception as e:
                        print("[rpicam] restart failed:", e)
                time.sleep(interval)
            except Exception:
                time.sleep(interval)
    threading.Thread(target=_run, daemon=True).start()

# ===================== JPEG encode (size cap) =====================

def encode_jpeg_under_limit(img_bgr, quality_start: int = 85):
    """Encode to JPEG <= MAX_JPEG_BYTES by dropping quality if needed."""
    import cv2
    q = quality_start
    while q >= 30:
        ok, jpg = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, q])
        if not ok:
            return None
        b = jpg.tobytes()
        if len(b) <= MAX_JPEG_BYTES:
            return b
        q -= 5
    return None

# ===================== Snapshot =====================

def save_snapshot(img_bgr) -> str:
    """Save a BGR frame into SNAPSHOT_DIR with timestamp, return file path."""
    import cv2
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(SNAPSHOT_DIR, f"shot-{ts}.jpg")
    cv2.imwrite(path, img_bgr)
    print(f"[snapshot] saved: {path}")
    return path

# ===================== Console hotkeys (no GUI needed) =====================

def start_console_hotkeys():
    """
    Read single keys from TTY without creating an OpenCV window:
      o = open preview
      s = snapshot (latest decoded frame)
    """
    if not sys.stdin.isatty():
        print("[keys] non-interactive (no TTY); console hotkeys disabled")
        return

    def _run():
        global preview_enabled
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)  # read single chars
            while not stop_event.is_set():
                r, _, _ = select.select([fd], [], [], 0.05)
                if fd in r:
                    ch = os.read(fd, 1)
                    if not ch:
                        continue
                    c = chr(ch[0]).lower()
                    if c == "o":
                        preview_enabled = True
                        print("[preview] on (console)")
                    elif c == "s":
                        with _last_frame_lock:
                            if _last_frame is not None:
                                save_snapshot(_last_frame)
                            else:
                                print("[snapshot] no frame yet")
                time.sleep(0.01)
        except Exception as e:
            print("[keys] error:", e)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    threading.Thread(target=_run, daemon=True).start()

# ===================== rpicam-vid TCP decode (PyAV) =====================

def start_rpicam_tcp_capture(url: str = RPICAM_TCP_URL,
                             target_fps: float = TARGET_UPSTREAM_FPS,
                             show_preview: bool = SHOW_PREVIEW):
    """
    Decode H.264 over TCP from rpicam-vid.
    - Optional local preview (can be toggled on/off)
    - JPEG-encodes frames under MAX_JPEG_BYTES for model uplink
    """
    def _run():
        import av
        import cv2

        global preview_enabled, _last_frame

        preview_enabled = show_preview
        interval = 1.0 / max(1.0, target_fps)
        shown = False
        last_push = 0.0

        while not stop_event.is_set():
            try:
                print(f"[video] connecting: {url}")
                # Explicit raw H.264 with low probing for fast lock
                container = av.open(
                    url, mode="r", format="h264",
                    options={"probesize": "32", "analyzeduration": "0", "fflags": "nobuffer"},
                )
                stream = container.streams.video[0]
                stream.thread_type = "AUTO"

                for frame in container.decode(stream):
                    if stop_event.is_set():
                        break

                    img = frame.to_ndarray(format="bgr24")

                    # keep latest frame for snapshot/uplink
                    with _last_frame_lock:
                        _last_frame = img

                    # preview window (only when enabled)
                    if preview_enabled:
                        if not shown:
                            cv2.namedWindow(PREVIEW_WIN, cv2.WINDOW_NORMAL)
                            shown = True
                        cv2.imshow(PREVIEW_WIN, img)
                        key = cv2.waitKey(1) & 0xFF
                        if key == 27:  # Esc -> close preview only
                            if shown:
                                cv2.destroyWindow(PREVIEW_WIN)
                                shown = False
                            preview_enabled = False
                            print("[preview] closed (ESC)")
                        elif key in (ord("p"), ord("P")):
                            if shown:
                                cv2.destroyWindow(PREVIEW_WIN)
                                shown = False
                            preview_enabled = False
                            print("[preview] off (p)")
                        elif key in (ord("s"), ord("S")):
                            save_snapshot(img)
                    else:
                        # ensure preview window is closed
                        if shown:
                            try:
                                cv2.destroyWindow(PREVIEW_WIN)
                            except Exception:
                                pass
                            shown = False

                    # rate-limit upstream frames
                    now = time.time()
                    if now - last_push < interval:
                        continue
                    last_push = now

                    jpg = encode_jpeg_under_limit(img)
                    if jpg:
                        latest_image.set(base64.b64encode(jpg).decode("ascii"))

            except Exception as e:
                print("[video] reconnect in 1s:", e)
                time.sleep(1)

        # cleanup window
        try:
            import cv2
            cv2.destroyWindow(PREVIEW_WIN)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()

# ===================== DashScope callback =====================

class MyCallback(OmniRealtimeCallback):
    def __init__(self):
        super().__init__()
        self.asr_text = ""
        self.ai_text = ""

    def on_open(self) -> None:
        global pya, mic_stream, b64_player
        print("[audio] open mic")
        pya = pyaudio.PyAudio()
        mic_stream = pya.open(format=pyaudio.paInt16,
                              channels=MIC_CHANNELS,
                              rate=MIC_RATE,
                              input=True,
                              input_device_index=MIC_DEVICE_INDEX)
        b64_player = B64PCMPlayer(pya)

    def on_close(self, code, msg) -> None:
        print(f"[session] closed: code={code}, msg={msg}")
        stop_event.set()

    def on_event(self, response: dict) -> None:
        try:
            t = response.get("type")
            if t == "response.audio_transcript.delta":
                delta = response.get("delta", "")
                self.asr_text += delta
                push_dialogue("user", self.asr_text)

            elif t == "conversation.item.input_audio_transcription.completed":
                final_text = response.get("transcript", "")
                self.asr_text = final_text
                push_dialogue("user", final_text)

            elif t == "response.text.delta":
                delta = response.get("delta", "")
                self.ai_text += delta
                push_dialogue("ai", self.ai_text)

            elif t == "response.text.completed" and "text" in response:
                final_ai = response["text"]
                self.ai_text = final_ai
                push_dialogue("ai", final_ai)

            elif t == "response.audio.delta":
                chunk_b64 = response.get("delta")
                if chunk_b64 and b64_player:
                    b64_player.add_data(chunk_b64)

            elif t == "input_audio_buffer.speech_started":
                if b64_player:
                    b64_player.cancel_playing()

        except Exception as e:
            print("[event] error:", e)

# ===================== Main =====================

if __name__ == "__main__":
    init_dashscope_api_key()
    start_dialogue_ws_server()

    # 1) bring up camera pipeline and helpers
    start_rpicam_if_needed()
    start_rpicam_tcp_capture()
    watchdog_rpicam()
    start_console_hotkeys()

    print("[main] initializing ...")
    os.makedirs("data", exist_ok=True)
    record_pcm_file = open("data/record_16khz.pcm", "wb")

    # 2) realtime session
    callback = MyCallback()
    conversation = OmniRealtimeConversation(
        model="qwen-omni-turbo-realtime-latest",
        callback=callback,
    )
    conversation.connect()
    conversation.update_session(
        output_modalities=[MultiModality.AUDIO, MultiModality.TEXT],
        voice=VOICE,
        input_audio_format=AudioFormat.PCM_16000HZ_MONO_16BIT,   # we resample locally to 16k
        output_audio_format=AudioFormat.PCM_24000HZ_MONO_16BIT,
        enable_input_audio_transcription=True,
        input_audio_transcription_model="gummy-realtime-v1",
        enable_turn_detection=True,
        turn_detection_type="server_vad",
        system_prompt="你是一位儿童陪伴机器人，语言和蔼",
    )

    def on_sigint(sig, frame):
        print("[main] SIGINT, shutting down ...")
        stop_event.set()
        with contextlib.suppress(Exception):
            conversation.close()
        with contextlib.suppress(Exception):
            if b64_player:
                b64_player.shutdown()
        stop_rpicam_if_started()
        sys.exit(0)

    signal.signal(signal.SIGINT, on_sigint)
    print("[main] Hotkeys: preview ON: [p]/[Esc] close, [s] snapshot | preview OFF: [o] open, [s] snapshot")
    print("[main] Press Ctrl+C to exit")

    # 3) audio capture → resample → uplink; video uplink comes from decode thread
    while not stop_event.is_set():
        if mic_stream:
            try:
                data = mic_stream.read(AUDIO_READ_SAMPLES, exception_on_overflow=False)
                pcm48 = np.frombuffer(data, dtype=np.int16)
                pcm16_f = soxr.resample(pcm48, MIC_RATE, TARGET_RATE)
                pcm16 = pcm16_f.astype(np.int16).tobytes()

                record_pcm_file.write(pcm16)
                conversation.append_audio(base64.b64encode(pcm16).decode("ascii"))

                with contextlib.suppress(Exception):
                    frame_b64 = latest_image.get()
                    if frame_b64:
                        conversation.append_video(frame_b64)

            except Exception as e:
                print("[uplink] audio/video error:", e)
                time.sleep(0.02)
        else:
            time.sleep(0.02)
