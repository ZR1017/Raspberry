# resampler.py
import numpy as np

class AudioBlockResampler:
    """
    48kHz/mono/int16 -> 16kHz/mono/int16 流式块重采样
    优先尝试 soxr 或 samplerate；都没有则使用 numpy 线性插值兜底。
    """
    def __init__(self, in_sr=48000, out_sr=16000, in_channels=1):
        self.in_sr = in_sr
        self.out_sr = out_sr
        self.in_channels = in_channels
        self._backend = None
        try:
            import soxr  # type: ignore
            self._backend = 'soxr'
            self._soxr = soxr
        except Exception:
            try:
                import samplerate  # type: ignore
                self._backend = 'samplerate'
                self._samplerate = samplerate
            except Exception:
                self._backend = 'numpy'

    def _to_mono(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 2 and x.shape[1] > 1:
            # 立体声->单声道
            return x.astype(np.int32).mean(axis=1).astype(np.int16)
        return x.reshape(-1)

    def process(self, pcm16_bytes: bytes) -> bytes:
        # bytes -> int16
        x = np.frombuffer(pcm16_bytes, dtype=np.int16)
        if self.in_channels > 1:
            x = x.reshape(-1, self.in_channels)
            x = self._to_mono(x)

        if self._backend == 'soxr':
            y = self._soxr.resample(x.astype(np.float32), self.in_sr, self.out_sr)
            y = np.clip(y, -32768, 32767).astype(np.int16)
        elif self._backend == 'samplerate':
            y = self._samplerate.resample(x.astype(np.float32), self.out_sr / self.in_sr, 'sinc_best')
            y = np.clip(y, -32768, 32767).astype(np.int16)
        else:
            # numpy 线性插值兜底
            ratio = self.out_sr / self.in_sr
            out_len = int(round(len(x) * ratio))
            if len(x) == 0 or out_len == 0:
                return b""
            xp = np.linspace(0, 1, num=len(x), endpoint=False)
            fp = x.astype(np.float32)
            x_new = np.linspace(0, 1, num=out_len, endpoint=False)
            y = np.interp(x_new, xp, fp).astype(np.int16)

        return y.tobytes()
