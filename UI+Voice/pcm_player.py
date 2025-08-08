import threading
import time
import pyaudio

class PlayerCallback:
    def on_play_end(self):
        pass

class PcmPlayer:
    def __init__(self, callback: PlayerCallback = None):
        self.callback = callback if callback is not None else PlayerCallback()
        self.player = pyaudio.PyAudio()
        self.stream = self.player.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=24000,
            output=True
        )
        self.play_thread = None
        self.frame_data_queue = []
        self._is_end = False
        self._is_playing = False        # 新增1：标记是否正在播放

    def start_play(self):
        self._is_end = False
        self._is_playing = True        # 新增2：开始播放
        self.stream.start_stream()
        self.play_thread = threading.Thread(target=self._play_in_thread)
        self.play_thread.start()

    def _play_in_thread(self):
        while self.frame_data_queue or not self._is_end:
            if len(self.frame_data_queue) == 0:
                time.sleep(0.1)
                continue
            frame_data = self.frame_data_queue.pop(0)
            self.stream.write(frame_data)
        self._is_playing = False      # 新增3：结束后不再播放
        if self._is_end:
            self.stream.stop_stream()
            self.callback.on_play_end()

    def play(self, frame_data):
        self.frame_data_queue.append(frame_data)

    def stop_play(self):
        self._is_end = True

    def cancel_play(self):
        self.frame_data_queue.clear()
        self._is_end = True
        self._is_playing = False      # 新增4：打断时也标记为未播放

    def is_playing(self):
        return self._is_playing       # 新增5：返回播放状态

    def __del__(self):
        self.stream.close()
        self.player.terminate()
