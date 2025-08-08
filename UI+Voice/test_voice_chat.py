import sys
import time
import threading
import tkinter as tk
from pcm_player import PcmPlayer, PlayerCallback
from pcm_recorder import Recorder
from aliyun.tongyi.voice_chat import Conversation, VoiceChatCallback
from aliyun.tongyi.states.dialog_state import DialogState
from aliyun.tongyi.utils.logging import _log

# WebSocket服务的URL地址
ws_url = ""
# 应用程序的唯一标识符,由语音服务管控台获取
appkey = ""
# 访问系统的令牌，可在语音管控台生成临时token
token = ""
g_dialog_id = None

# log 开关
_log.disabled = False

class MyApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("儿童陪伴机器人-语音对话Demo")
        self.geometry("500x400")
        self.textbox = tk.Text(self, height=18, width=60, font=("微软雅黑", 12))
        self.textbox.pack(pady=10)
        self.button = tk.Button(self, text="按住说话", height=2, width=20, bg="#5cb85c", fg="white", font=("微软雅黑", 14))
        self.button.pack(pady=20)
        self.button.bind('<ButtonPress-1>', self.on_button_press)
        self.button.bind('<ButtonRelease-1>', self.on_button_release)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def update_text(self, text):
        self.textbox.insert(tk.END, text + "\n")
        self.textbox.see(tk.END)  # 保持滚动到底部

    def on_button_press(self, event):
        threading.Thread(target=on_button1_click, args=(event,)).start()  # 线程防止卡UI

    def on_button_release(self, event):
        threading.Thread(target=on_button2_click, args=(event,)).start()

    def on_close(self):
        self.destroy()
        sys.exit(0)

# 定义播放器及其回调回调
class PcmPlayerCallback(PlayerCallback):
    def on_play_end(self):
        _log.debug("on play end")
        conversation.local_responding_ended(g_dialog_id)

_player_callback = PcmPlayerCallback()
pcm_play = PcmPlayer(_player_callback)

# 定义录音工具类及其回调
def audio_callback(indata, frames, time, status):
    if status:
        print(status)
    buffer = indata.tobytes()
    conversation.send_audio_data(buffer)

pcm_recorder = Recorder(audio_callback)

# 定义voice chat服务回调
class ChatCallback(VoiceChatCallback):
    def on_connected(self):
        _log.debug("connected with server.")

    def on_started(self, dialog_id):
        global g_dialog_id
        g_dialog_id = dialog_id

    def on_stopped(self):
        pass

    def on_state_changed(self, state: DialogState):
        if state == DialogState.LISTENING:
            app.update_text("【系统】开始收音...请提问")
        elif state == DialogState.THINKING:
            app.update_text("【系统】思考中...请耐心等待")
        elif state == DialogState.RESPONDING:
            app.update_text("【系统】正在回答...")

    def on_speech_audio_data(self, data: bytes):
        pcm_play.play(data)

    def on_error(self, error):
        _log.error(error)
        sys.exit(1)

    def on_responding_started(self):
        conversation.local_responding_started(g_dialog_id)
        pcm_play.start_play()

    def on_responding_ended(self, payload):
        _log.debug("on responding ended")
        pcm_play.stop_play()

    def on_speech_content(self, payload):
        if payload is not None and 'text' in payload:
            if payload.get('finished', False):
                app.update_text(f"【你说】{payload['text']}")

    def on_responding_content(self, payload):
        if payload is not None and 'text' in payload:
            if payload.get('finished', False):
                app.update_text(f"【小乐】{payload['text']}")

    def on_request_accepted(self):
        pcm_play.cancel_play()

    def on_close(self, close_status_code, close_msg):
        _log.debug("close with status code: %d, msg: %s" % (close_status_code, close_msg))

callback = ChatCallback()
conversation = Conversation()
conversation.create_conversation(
    url=ws_url,
    voice_chat_callback=callback,
    appkey=appkey,
    token=token,
    model_id="qwen-plus",
    voice="longxiaoxia",
    prompt="你是个有用的助手"
)

def start_speech():
    _log.debug("start_and_send_audio")
    while DialogState.LISTENING is not conversation.get_dialog_state():
        time.sleep(0.1)
    conversation.start_speech(g_dialog_id)
    _log.debug("create audio recording...")
    pcm_recorder.start()

def stop_speech():
    pcm_recorder.stop()
    conversation.stop_speech(g_dialog_id)

def on_button1_click(event):
    if DialogState.LISTENING is not conversation.get_dialog_state():
        conversation.interrupt(g_dialog_id)
    start_speech()
    _log.debug("click to start asr")

def on_button2_click(event):
    stop_speech()
    _log.debug("click to stop asr")

if __name__ == "__main__":
    global app
    app = MyApp()
    if 'g_dialog_id' in globals() and g_dialog_id is not None:
        conversation.start(g_dialog_id)
    else:
        conversation.start(None)
    app.mainloop()
