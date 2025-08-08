import asyncio
import contextlib
import websockets
import threading
import json
import os
import base64
import signal
import sys
import pyaudio
import dashscope
import webbrowser
from dashscope.audio.qwen_omni import *

from B64PCMPlayer import B64PCMPlayer

voice = 'Chelsie'
pya = None
mic_stream = None
b64_player = None
conversation = None

# ---- 摄像头推流WebSocket服务 ----
class ThreadSafeImageB64:
    def __init__(self):
        self.lock = threading.Lock()
        self.image = None
    def get(self):
        with self.lock:
            image = self.image
            self.image = None
            return image
    def set(self, image):
        with self.lock:
            self.image = image

latest_image = ThreadSafeImageB64()

def start_receive_image():
    async def handler(websocket):
        print('连接到前端摄像头')
        async for message in websocket:
            if isinstance(message, bytes):
                latest_image.set(base64.b64encode(message).decode('ascii'))
        print('前端摄像头连接结束')
    async def main():
        async with websockets.serve(handler, "localhost", 5000):
            print("WebSocket server started on ws://localhost:5000/video")
            await asyncio.Future()
    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()

# ---- 对话WebSocket推送（支持流式增量） ----
dialogue_clients = set()
dialogue_queue = asyncio.Queue()

def start_dialogue_ws_server():
    async def handler(websocket):
        dialogue_clients.add(websocket)
        try:
            async for msg in websocket:
                pass
        finally:
            dialogue_clients.remove(websocket)

    async def broadcaster():
        while True:
            msg = await dialogue_queue.get()
            for ws in list(dialogue_clients):
                if ws.open:
                    try:
                        await ws.send(msg)
                    except Exception:
                        dialogue_clients.remove(ws)

    async def main():
        async with websockets.serve(handler, "localhost", 5678, ping_interval=None):
            print("Dialogue WebSocket server started at ws://localhost:5678/dialogue")
            asyncio.create_task(broadcaster())
            await asyncio.Future()
    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()

def push_dialogue(role, text):
    # 只在loop内put_nowait，不要跨线程run_coroutine_threadsafe
    try:
        dialogue_queue.put_nowait(json.dumps({'type': role, 'text': text}))
    except Exception as e:
        print(f"[PushDialogueError] {e}")

def open_camera_page():
    html_path = os.path.abspath(os.path.join(os.path.dirname(__file__), 'web_ui', 'camera.html'))
    if not os.path.exists(html_path):
        print("camera.html 文件不存在，请检查路径！")
        return
    webbrowser.open('file://' + html_path)
    print("已自动弹出摄像头采集页面")

def init_dashscope_api_key():
    if 'DASHSCOPE_API_KEY' in os.environ:
        dashscope.api_key = os.environ['DASHSCOPE_API_KEY']
    else:
        dashscope.api_key = ''   # 用你自己的Key

# ---- 语音流与AI流回调 ----
class MyCallback(OmniRealtimeCallback):
    def __init__(self):
        super().__init__()
        self.asr_text = ""   # 实时ASR累计
        self.ai_text = ""    # 实时AI累计
    def on_open(self) -> None:
        global pya, mic_stream, b64_player
        print('connection opened, init microphone')
        pya = pyaudio.PyAudio()
        mic_stream = pya.open(format=pyaudio.paInt16,
                              channels=1,
                              rate=16000,
                              input=True)
        b64_player = B64PCMPlayer(pya)
    def on_close(self, close_status_code, close_msg) -> None:
        print('connection closed with code: {}, msg: {}, destroy microphone'.format(close_status_code, close_msg))
        sys.exit(0)
    def on_event(self, response: str) -> None:
        try:
            global conversation, b64_player
            type = response['type']
            # 实时语音识别增量
            if type == 'response.audio_transcript.delta':
                delta = response['delta']
                self.asr_text += delta
                push_dialogue('user', self.asr_text)
                print(f"[ASR][delta] {delta}")
            # 语音识别最终结果
            if type == 'conversation.item.input_audio_transcription.completed':
                final_text = response['transcript']
                self.asr_text = final_text
                push_dialogue('user', final_text)
                print(f"[ASR][final] {final_text}")
            # AI大模型流式增量
            if type == 'response.text.delta':
                delta = response['delta']
                self.ai_text += delta
                push_dialogue('ai', self.ai_text)
                print(f"[AI][delta] {delta}")
            # AI完整回复
            if type == 'response.text.completed' and 'text' in response:
                final_ai = response['text']
                self.ai_text = final_ai
                push_dialogue('ai', final_ai)
                print(f"[AI][final] {final_ai}")
            # AI语音流
            if type == 'response.audio.delta':
                recv_audio_b64 = response['delta']
                b64_player.add_data(recv_audio_b64)
            # 其它流程控制
            if type == 'input_audio_buffer.speech_started':
                print('======VAD Speech Start======')
                b64_player.cancel_playing()
            if type == 'response.done':
                print('======RESPONSE DONE======')
                print('[Metric] response: {}, first text delay: {}, first audio delay: {}'.format(
                    conversation.get_last_response_id(),
                    conversation.get_last_first_text_delay(),
                    conversation.get_last_first_audio_delay(),
                ))
        except Exception as e:
            print('[Error] {}'.format(e))
            return

if __name__ == '__main__':
    init_dashscope_api_key()
    start_receive_image()
    start_dialogue_ws_server()
    open_camera_page()
    print('Initializing ...')
    record_pcm_file = open('data/record_16khz.pcm', 'wb')

    callback = MyCallback()
    conversation = OmniRealtimeConversation(
        model='qwen-omni-turbo-realtime-latest',
        callback=callback,
    )
    conversation.connect()
    conversation.update_session(
        output_modalities=[MultiModality.AUDIO, MultiModality.TEXT],
        voice=voice,
        input_audio_format=AudioFormat.PCM_16000HZ_MONO_16BIT,
        output_audio_format=AudioFormat.PCM_24000HZ_MONO_16BIT,
        enable_input_audio_transcription=True,
        input_audio_transcription_model='gummy-realtime-v1',
        enable_turn_detection=True,
        turn_detection_type='server_vad',
        system_prompt="你是一位儿童陪伴机器人，语言和蔼"
    )

    def signal_handler(sig, frame):
        print('Ctrl+C pressed, stop recognition ...')
        conversation.close()
        if b64_player:
            b64_player.shutdown()
        print('omni realtime stopped.')
        sys.exit(0)
    signal.signal(signal.SIGINT, signal_handler)
    print("Press 'Ctrl+C' to stop conversation...")

    while True:
        if mic_stream:
            audio_data = mic_stream.read(3200, exception_on_overflow=False)
            record_pcm_file.write(audio_data)
            audio_b64 = base64.b64encode(audio_data).decode('ascii')
            conversation.append_audio(audio_b64)
            with contextlib.suppress(Exception):
                video_frame = latest_image.get()
                if video_frame:
                    conversation.append_video(video_frame)
        else:
            break
