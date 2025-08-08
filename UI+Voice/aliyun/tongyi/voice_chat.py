import json
import time
import websocket
import threading
import uuid
from aliyun.tongyi.utils.logging import _log
import aliyun.tongyi.utils.params as params
import aliyun.tongyi.states.dialog_state as dialog_state


class VoiceChatCallback:
    """
    语音聊天回调类，用于处理语音聊天过程中的各种事件。
    """

    def on_started(self, dialog_id: str) -> None:
        """
        通知对话开始

        :param dialog_id: 回调对话ID
        """
        pass

    def on_stopped(self) -> None:
        """
        通知对话停止
        """
        pass

    def on_state_changed(self, state: 'dialog_state.DialogState') -> None:
        """
        对话状态改变

        :param state: 新的对话状态
        """
        pass

    def on_speech_audio_data(self, data: bytes) -> None:
        """
        合成音频数据回调

        :param data: 音频数据
        """
        pass

    def on_error(self, error) -> None:
        """
        发生错误时调用此方法。

        :param error: 错误信息
        """
        pass

    def on_connected(self) -> None:
        """
        成功连接到服务器后调用此方法。
        """
        pass

    def on_responding_started(self):
        """
        回复开始回调
        """
        pass

    def on_speech_end(self):
        pass

    def on_responding_ended(self, payload):
        """
        回复结束
        """
        pass

    def on_speech_content(self, payload):
        """
        语音识别文本

        :param payload: text
        """
        pass

    def on_responding_content(self, payload):
        """
        大模型回复文本。

        :param payload: text
        """
        pass

    def on_request_accepted(self):
        """
        打断请求被接受。
        """
        pass

    def on_close(self, close_status_code, close_msg):
        """
        连接关闭时调用此方法。

        :param close_status_code: 关闭状态码
        :param close_msg: 关闭消息
        """
        pass


class Conversation:
    """
    用于管理WebSocket连接以进行语音聊天的服务类。
    """

    def __init__(self):
        self._voice_detection = None
        self.response = None
        self.thread = None
        self.request = Request()
        self._callback = None
        self.url = None
        self.appkey = None
        self.token = None
        self.model_id = None
        self.voice = None
        self.prompt = None
        self.max_end_silence = None
        self.ws = None
        self.sample_rate = None
        self.dialog_state = dialog_state.StateMachine()

    def create_conversation(self,
                            url: str,
                            voice_chat_callback: VoiceChatCallback,
                            appkey: str,
                            token: str,
                            model_id: str,
                            voice: str,
                            prompt: str, max_end_silence: int = None, outbound_sample_rate=24000):
        """
        创建一个语音对话会话。

        此方法用于初始化一个新的voice_chat会话，设置必要的参数以准备开始与模型的交互。

        :param max_end_silence: 最大结束静音时间
        :param url: (str) API的URL地址。
        :param voice_chat_callback: (VoiceChatCallback) 回调对象，用于处理来自服务器的消息。
        :param appkey: (str) 应用程序密钥，用于应用验证。
        :param token: (str) 访问令牌，用于授权请求。
        :param model_id: (str) 模型ID，指定要使用的通义千问模型id。
        :param voice: (str) 语音类型，定义合成语音的音色。
        :param prompt: (str) 提示信息，提供给AI模型的prompt。
        :param outbound_sample_rate: tts采样率
        """
        self._callback = voice_chat_callback
        self.url = url
        self.appkey = appkey
        self.token = token
        self.model_id = model_id
        self.voice = voice
        self.prompt = prompt
        if max_end_silence:
            self.max_end_silence = max_end_silence
        if outbound_sample_rate:
            self.sample_rate = outbound_sample_rate
        self.response = Response(self.dialog_state, self._callback)

    def _on_message(self, ws, message):
        # _log.debug(f"Received message: {message}")
        if isinstance(message, str):
            self.response.handle_text_response(message)
        elif isinstance(message, (bytes, bytearray)):
            self.response.handle_binary_response(message)

    def _on_error(self, ws, error):
        _log.error(f"Error: {error}")
        if self._callback:
            self._callback.on_error(error)

    def _on_close(self, ws, close_status_code, close_msg):
        _log.info("WebSocket connection closed with status {} and message {}".format(close_status_code, close_msg))
        self._callback.on_close(close_status_code, close_msg)

    def _on_open(self, ws):
        self._callback.on_connected()

    # def _on_pong(self, _):
    #     _log.debug("on pong")

    def start(self, dialog_id, enable_voice_detection=False):
        """
        初始化WebSocket连接并发送启动请求
        :param dialog_id: 上下位继承标志位。新对话无需设置。
               如果继承之前的对话历史，则需要记录之前的dialog_id并传入
        :param enable_voice_detection: 是否开启语音检测,可选参数 默认False
        """
        self._voice_detection = enable_voice_detection
        self.__connect(self.token)
        self.__send_start_request(dialog_id)

    def set_advanced_attributes(self, attributes):
        """
        设置高级参数
        :param attributes: 高级参数
        """
        self.request.set_advanced_attributes(attributes)

    def start_speech(self, dialog_id):
        """开始上传语音数据"""
        _send_speech_json = self.request.get_command_request("SendSpeech", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def send_audio_data(self, speechData):
        """发送语音数据"""
        self.__send_binary_frame(speechData)

    def stop_speech(self, dialog_id):
        """停止上传语音数据"""
        _send_speech_json = self.request.get_command_request("StopSpeech", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def interrupt(self, dialog_id):
        """请求服务端开始说话"""
        _send_speech_json = self.request.get_command_request("RequestToSpeak", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def request_to_respond_synthesis(self, dialog_id, text):
        """请求服务端直接文本合成语音"""
        _send_speech_json = self.request.get_request_to_response_json("RequestToRespond",
                                                                      params.REQUEST_TO_RESPONSE_TYPE_TRANSCRIPT,
                                                                      dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def request_to_respond_prompt(self, dialog_id, text):
        """请求服务端通过文本请求回复文本答复"""
        _send_speech_json = self.request.get_request_to_response_json("RequestToRespond",
                                                                      params.REQUEST_TO_RESPONSE_TYPE_PROMPT, dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def local_responding_started(self, dialog_id):
        """本地tts播放开始"""
        _send_speech_json = self.request.get_command_request("LocalRespondingStarted", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def local_responding_ended(self, dialog_id):
        """本地tts播放结束"""
        _send_speech_json = self.request.get_command_request("LocalRespondingEnded", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def stop(self, dialog_id):
        _send_speech_json = self.request.get_command_request("Stop", dialog_id)
        self.__send_txt_frame(_send_speech_json)

    def get_dialog_state(self) -> dialog_state.DialogState:
        return self.dialog_state.get_current_state()

    """内部方法"""

    def __send_start_request(self, dialog_id: str):
        """发送'Start'请求"""
        _start_json = self.request.get_start_request(
            direction_name="Start",
            app_key=self.appkey,
            dialog_id=dialog_id,
            model_id=self.model_id,
            prompt=self.prompt,
            voice=self.voice,
            voice_detection_enabled=self._voice_detection,
            max_end_silence=self.max_end_silence,
            sample_rate=self.sample_rate)
        # send start request
        self.__send_txt_frame(_start_json)

    def _run_forever(self):
        self.ws.run_forever(ping_interval=5, ping_timeout=4)

    def __connect(self, token):
        """初始化WebSocket连接并发送启动请求。"""
        self.ws = websocket.WebSocketApp(self.url, header=self.request.get_websocket_header(token),
                                         on_open=self._on_open,
                                         on_message=self._on_message,
                                         on_error=self._on_error,
                                         on_close=self._on_close)
        self.thread = threading.Thread(target=self._run_forever)
        self.ws.ping_interval = 3
        self.thread.daemon = True
        self.thread.start()

        self.__wait_for_connection()

    def __wait_for_connection(self):
        """等待WebSocket连接建立"""
        timeout = 5
        start_time = time.time()
        while not (self.ws.sock and self.ws.sock.connected) and (time.time() - start_time) < timeout:
            time.sleep(0.1)  # 短暂休眠，避免密集轮询

    def __send_txt_frame(self, text: str):
        _log.info('send text frame : %s' % text)
        self.ws.send(text)

    def __send_binary_frame(self, binary: bytes):
        # _log.info('send binary frame length: %d' % len(binary))
        self.ws.send(binary, websocket.ABNF.OPCODE_BINARY)


# generate random uuid
def get_random_uuid():
    return uuid.uuid4().hex


class Request:
    def __init__(self):
        # websocket header
        self.ws_headers = None

        # request body for voice chat
        self.header = None
        self.body = None
        self.__appkey = None
        # params
        self.dialog_id = None
        self.task_id = None
        self.attr_context_depth = 'all'
        self.attr_enable_search = 'false'
        self.user_define_advanced_attributes = None

    def set_advanced_attributes(self, advance_attributes: dict):
        self.user_define_advanced_attributes = advance_attributes

    def get_websocket_header(self, token):
        self.ws_headers = {
            "X-NLS-Token": token,
        }
        _log.debug('websocket header: {}'.format(self.ws_headers))
        return self.ws_headers

    def get_command_request(self, command: str, dialog_id: str) -> str:
        """
        构建语音聊天服务的命令请求数据.
        :param command: 命令.
        :return: 命令请求字典.
        """
        self.get_voice_chat_request_header(command)
        cmd = {
            "header": self.header,
            "payload": {
                "dialog_id": dialog_id
            }
        }
        return json.dumps(cmd)

    def get_request_to_response_json(self, command: str, dialog_id: str, type: str, text: str) -> str:
        """
        构建语音聊天服务的命令请求数据.
        :param command: 命令.
        :param type: 服务应该采取的交互类型，transcript 表示直接把文本转语音，prompt 表示把文本送大模型回答
        :param text: 文本.
        :return: 命令请求字典.
        """
        self.get_voice_chat_request_header(command)
        cmd = {
            "header": self.header,
            "body": {
                "dialog_id": dialog_id,
                "type": type,
                "text": text
            }
        }
        return json.dumps(cmd)

    def get_start_request(self, direction_name: str,
                          app_key: str,
                          dialog_id: str,
                          model_id: str,
                          prompt: str,
                          voice: str,
                          voice_detection_enabled: bool,
                          max_end_silence=None, sample_rate=None) -> str:
        """
        构建语音聊天服务的启动请求数据.

        :param max_end_silence: 最大结束静音时间.
        :param direction_name: 目录名称.
        :param app_key: 应用密钥.
        :param dialog_id: 对话ID.
        :param model_id: 模型ID.
        :param prompt: 提示信息.
        :param voice: 语音类型.
        :param voice_detection_enabled: 是否启用语音检测.
        :param sample_rate: 采样率.
        :return: 启动请求字典.
        """
        self.__appkey = app_key
        self.get_voice_chat_request_header(direction_name)
        self.get_voice_chat_request_body(dialog_id, model_id, prompt, voice, voice_detection_enabled, max_end_silence, sample_rate)

        cmd = {
            "header": self.header,
            "payload": self.body
        }
        return json.dumps(cmd)

    def get_voice_chat_request_header(self, direction_name):
        if self.task_id is None:
            self.task_id = get_random_uuid()

        self.header = {
            "namespace": "VoiceChat",
            "name": direction_name,
            "appkey": self.__appkey,
            "message_id": get_random_uuid(),
            "task_id": self.task_id
        }
        return None

    def get_voice_chat_request_body(self, dialog_id, model_id, prompt, voice, voice_detection_enabled,
                                    max_end_silence=None, sample_rate=None):
        body_sample_rate = 24000 if sample_rate is None else sample_rate
        dialog_attributes = {
            "model_id": model_id,
            "prompt": prompt,
            "voice": voice,
            "inbound_format": "pcm",
            "voice_detection_enabled": voice_detection_enabled,
            "outbound_format": "pcm",
            "outbound_sample_rate": body_sample_rate,
        }
        advance_attributes = {
            "context_depth": self.attr_context_depth,
            "enable_search": self.attr_enable_search
        }
        if max_end_silence:
            advance_attributes["max_end_silence"] = max_end_silence

        if self.user_define_advanced_attributes:
            advance_attributes.update(self.user_define_advanced_attributes)


        self.body = {
            "user_agent": "python",
            "device_id": "test_device_id",
            "dialog_attributes": dialog_attributes,
            "advanced_attributes": advance_attributes
        }
        if dialog_id:
            self.body["dialog_id"] = dialog_id

        return self.body


class Response:
    def __init__(self, state: dialog_state.StateMachine, callback: VoiceChatCallback):
        super().__init__()
        self.dialog_id = None  # 对话ID.
        self.dialog_state = state
        self._callback = callback

    def handle_text_response(self, response_json: str):
        """
        处理语音聊天服务的响应数据.
        :param response_json: 从服务接收到的原始JSON字符串响应。
        """
        _log.debug('<<<recv {}'.format(response_json))
        try:
            # 尝试将消息解析为JSON
            json_data = json.loads(response_json)
            status = json_data["header"]["status"]
            if status != 20000000:
                _log.error("Server returned error message: %s" % json_data["header"]["status_text"])
                return None

            response_name = json_data["header"]["name"]
            if response_name == params.RESPONSE_NAME_STARTED:
                self._handle_started(json_data["payload"])
            elif response_name == params.RESPONSE_NAME_STOPPED:
                self._handle_stopped()
            elif response_name == params.RESPONSE_NAME_STATE_CHANGED:
                self._handle_state_changed(json_data["payload"]["state"])
                _log.debug("service response change state: %s" % json_data["payload"]["state"])
            elif response_name == params.RESPONSE_NAME_REQUEST_ACCEPTED:
                self._handle_request_accepted()
            elif response_name == params.RESPONSE_NAME_SPEECH_ENDED:
                self._handle_speech_ended()
            elif response_name == params.RESPONSE_NAME_RESPONDING_STARTED:
                self._handle_responding_started()
            elif response_name == params.RESPONSE_NAME_RESPONDING_ENDED:
                self._handle_responding_ended(json_data["payload"])
            elif response_name == params.RESPONSE_NAME_SPEECH_CONTENT:
                self._handle_speech_content(json_data["payload"])
            elif response_name == params.RESPONSE_NAME_RESPONDING_CONTENT:
                self._handle_responding_content(json_data["payload"])
            else:
                _log.error("Unknown response name: {}", response_name)
            # 调用JSON回调
            # if EventType.STARTED == event:
            #     self.start_event.set()
            # else:
            #     pass
        except json.JSONDecodeError:
            _log.error("Failed to parse message as JSON.")

    def handle_binary_response(self, message: bytes):
        # _log.debug('<<<recv binary {}'.format(len(message)))
        self._callback.on_speech_audio_data(message)

    def _handle_request_accepted(self):
        self._callback.on_request_accepted()

    def _handle_started(self, payload: dict):
        self.dialog_id = payload["dialog_id"]
        self._callback.on_started(self.dialog_id)

    def _handle_stopped(self):
        self._callback.on_stopped()

    def _handle_state_changed(self, state: str):
        """
        处理语音聊天状态流转.
        :param state: 状态.
        """
        self.dialog_state.change_state(state)
        self._callback.on_state_changed(self.dialog_state.get_current_state())

    def _handle_speech_ended(self):
        self._callback.on_speech_end()

    def _handle_responding_started(self):
        self._callback.on_responding_started()

    def _handle_responding_ended(self, payload: dict):
        self._callback.on_responding_ended(payload)

    def _handle_speech_content(self, payload: dict):
        self._callback.on_speech_content(payload)

    def _handle_responding_content(self, payload: dict):
        self._callback.on_responding_content(payload)
