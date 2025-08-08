import sounddevice as sd  # To record audio


class Recorder:
    def __init__(self, callback):
        # Open stream
        self.stream = sd.InputStream(samplerate=16000,
                                     channels=1,
                                     dtype='int16',
                                     blocksize=1600,
                                     callback=callback)

    def start(self):
        self.stream.start()

    def stop(self):
        self.stream.stop()

    def __del__(self):
        self.stream.close()

