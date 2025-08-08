import sys
import os
import threading
from PySide6.QtCore import Signal, QObject, QCoreApplication, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QMainWindow, QApplication, QLabel, QSizePolicy
from mainui import Ui_MainWindow

from pcm_player import PcmPlayer, PlayerCallback
from pcm_recorder import Recorder
from aliyun.tongyi.voice_chat import Conversation, VoiceChatCallback
from aliyun.tongyi.states.dialog_state import DialogState
from aliyun.tongyi.utils.logging import _log

ws_url = ""
appkey = ""
token = ""
g_dialog_id = None
_log.disabled = False

class AliyunSignals(QObject):
    user_text_signal = Signal(str)
    ai_text_signal = Signal(str)

def clean_text(text):
    """去除AI回复中的###、**、---等杂质"""
    import re
    text = re.sub(r"[#*`]+", "", text)
    text = re.sub(r"-{3,}", "", text)
    return text.strip()

class windowUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.main_ui = Ui_MainWindow()
        self.main_ui.setupUi(self)
        self.setWindowIcon(QIcon('./source/favicon.png'))
        self.setStyleSheet("""
            QMainWindow {
                background-image: url('./source/kids_bg.png');
                background-repeat: no-repeat;
                background-position: center;
            }
            QLabel#label_ai, QLabel#label_me {
                background-color: #FFF9C4;
                border: 2px solid #FFD54F;
                border-radius: 12px;
                padding: 12px 16px;
                font-family: "宋体", "Comic Sans MS";
                font-size: 18pt;
            }
            QPushButton {
                background-color: #FF8A65;
                color: white;
                border-radius: 16px;
                padding: 10px 20px;
                font-family: "幼圆";
                font-size: 12pt;
            }
            QPushButton:hover { background-color: #FF7043; }
            QPushButton:pressed { background-color: #FF5722; }
        """)

        # ======= 头像美化部分 =========
        self.icon_me = QLabel(self.main_ui.centralwidget)
        pix_me = QPixmap("./source/kid_icon.png")
        pix_me = pix_me.scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.icon_me.setPixmap(pix_me)
        self.icon_me.setFixedSize(80, 80)
        self.icon_me.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.icon_me.setStyleSheet("border-radius: 40px; background: transparent;")
        self.icon_ai = QLabel(self.main_ui.centralwidget)
        pix_ai = QPixmap("./source/robot_icon.png")
        pix_ai = pix_ai.scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.icon_ai.setPixmap(pix_ai)
        self.icon_ai.setFixedSize(80, 80)
        self.icon_ai.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.icon_ai.setStyleSheet("border-radius: 40px; background: transparent;")

        self.main_ui.horizontalLayout_me.insertWidget(0, self.icon_me)
        self.main_ui.horizontalLayout_ai.addWidget(self.icon_ai, 0, Qt.AlignVCenter | Qt.AlignRight)
        self.main_ui.label_ai.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        # 信号
        self.signals = AliyunSignals()
        self.signals.user_text_signal.connect(self.show_user_text)
        self.signals.ai_text_signal.connect(self.show_ai_text)

        self.main_ui.label_me.setText("")
        self.main_ui.label_ai.setText("请提问...")

        self.init_aliyun()

        self.main_ui.b_record.pressed.connect(self.on_press)
        self.main_ui.b_record.released.connect(self.on_release)

    def show_user_text(self, text):
        self.main_ui.label_me.setText(text)
        QCoreApplication.processEvents()

    def show_ai_text(self, text):
        clean = clean_text(text)
        self.main_ui.label_ai.setText(clean)
        QCoreApplication.processEvents()

    def on_press(self):
        # 支持TTS打断
        if hasattr(self.pcm_play, "is_playing") and self.pcm_play.is_playing():
            self.conversation.interrupt(g_dialog_id)
            self.pcm_play.cancel_play()
        threading.Thread(target=self.start_speech, daemon=True).start()

    def on_release(self):
        threading.Thread(target=self.stop_speech, daemon=True).start()

    # ===== 阿里云SDK集成 =====
    def init_aliyun(self):
        global g_dialog_id
        self.player_callback = PcmPlayerCallback(self)
        self.pcm_play = PcmPlayer(self.player_callback)
        self.recorder = Recorder(self.audio_callback)
        self.chat_callback = ChatCallback(self)
        self.conversation = Conversation()
        self.conversation.create_conversation(
            url=ws_url,
            voice_chat_callback=self.chat_callback,
            appkey=appkey,
            token=token,
            model_id="qwen-plus",
            voice="longxiaoxia",
            prompt="你是一位友好耐心的小助手，现在你要和小朋友对话。请用温柔的语气回答问题，语速要比正常慢，让小朋友能听清楚每一句话。每次回答要简单易懂，表达清晰亲切有情感。",
        )
        if g_dialog_id:
            self.conversation.start(g_dialog_id)
        else:
            self.conversation.start(None)

    def start_speech(self):
        while DialogState.LISTENING is not self.conversation.get_dialog_state():
            QCoreApplication.processEvents()
        self.conversation.start_speech(g_dialog_id)
        self.recorder.start()

    def stop_speech(self):
        self.recorder.stop()
        self.conversation.stop_speech(g_dialog_id)

    def audio_callback(self, indata, frames, time, status):
        buffer = indata.tobytes()
        self.conversation.send_audio_data(buffer)

# ====== SDK 回调类 ======
class PcmPlayerCallback(PlayerCallback):
    def __init__(self, win): self.win = win
    def on_play_end(self): self.win.conversation.local_responding_ended(g_dialog_id)
    def is_playing(self):
        return getattr(self.win.pcm_play, "_is_playing", False) if hasattr(self.win.pcm_play, "_is_playing") else False

class ChatCallback(VoiceChatCallback):
    def __init__(self, win): self.win = win
    def on_connected(self): pass
    def on_started(self, dialog_id):
        global g_dialog_id
        g_dialog_id = dialog_id
    def on_state_changed(self, state: DialogState): pass
    def on_speech_audio_data(self, data: bytes):
        self.win.pcm_play.play(data)
    def on_error(self, error): sys.exit(1)
    def on_responding_started(self):
        self.win.conversation.local_responding_started(g_dialog_id)
        self.win.pcm_play.start_play()
    def on_responding_ended(self, payload): self.win.pcm_play.stop_play()
    def on_speech_content(self, payload):
        if payload and 'text' in payload and payload.get('finished', False):
            self.win.signals.user_text_signal.emit(payload['text'])
    def on_responding_content(self, payload):
        if payload and 'text' in payload:
            self.win.signals.ai_text_signal.emit(payload['text'])
    def on_request_accepted(self): self.win.pcm_play.cancel_play()
    def on_close(self, close_status_code, close_msg): pass

if __name__ == "__main__":
    app = QApplication([])
    win = windowUI()
    win.show()
    app.exec()
