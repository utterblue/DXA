"""客户端音频能力：VAD 录音、WAV 处理、MCI 播放与轻量声纹特征。"""
from __future__ import annotations

import ctypes
import io
import math
import os
import struct
import tempfile
import threading
import time
import wave
from typing import Callable, Optional

try:
    import sounddevice as sd  # type: ignore
except Exception:  # noqa: BLE001
    sd = None

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

SAMPLE_RATE = 16_000
BLOCK = 800  # 50ms


def rms_of(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    count = len(pcm) // 2
    if count == 0:
        return 0.0
    total = 0
    for value in struct.unpack("<%dh" % count, pcm[:count * 2]):
        total += value * value
    return math.sqrt(total / count)


def wav_from_pcm(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buf.getvalue()


def wav_duration(data: bytes) -> float:
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            rate = handle.getframerate() or SAMPLE_RATE
            return handle.getnframes() / float(rate)
    except Exception:  # noqa: BLE001
        return 0.0


class Recorder:
    """按住说话或点击说话：静音自动结束 + 录音超时保护。"""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._active = False
        self._result: Optional[bytes] = None
        self._error: str = ""
        self._level_cb: Optional[Callable[[float], None]] = None

    @property
    def available(self) -> bool:
        return sd is not None

    @property
    def active(self) -> bool:
        return self._active

    def set_level_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        self._level_cb = callback

    def start(self, on_done: Callable[[Optional[bytes], str], None],
              max_seconds: float = 15.0, silence_ms: int = 800,
              min_seconds: float = 0.4, auto_stop: bool = True,
              sensitivity: float = 1.0) -> bool:
        if self._active:
            return False
        if sd is None:
            on_done(None, "未安装 sounddevice，无法使用麦克风")
            return False
        self._stop.clear()
        self._result = None
        self._error = ""
        self._active = True

        def worker() -> None:
            frames: list[bytes] = []
            noise_samples: list[float] = []
            speech_started = False
            silence_blocks = 0
            silence_limit = max(1, int(silence_ms / 50))
            started_at = time.time()
            try:
                with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK,
                                       channels=1, dtype="int16") as stream:
                    while not self._stop.is_set():
                        data, _overflow = stream.read(BLOCK)
                        pcm = bytes(data)
                        frames.append(pcm)
                        level = rms_of(pcm)
                        elapsed = time.time() - started_at
                        if len(noise_samples) < 8:
                            noise_samples.append(level)
                            dynamic_threshold = 600.0
                        else:
                            baseline = sum(noise_samples) / len(noise_samples)
                            dynamic_threshold = max(320.0, baseline * 3.2) / max(0.4, sensitivity)
                        if self._level_cb:
                            try:
                                self._level_cb(min(1.0, level / 4000.0))
                            except Exception:  # noqa: BLE001
                                pass
                        if not speech_started:
                            if level > dynamic_threshold and elapsed > 0.15:
                                speech_started = True
                        else:
                            if level < dynamic_threshold * 0.6:
                                silence_blocks += 1
                            else:
                                silence_blocks = 0
                        if auto_stop and speech_started and silence_blocks >= silence_limit \
                                and elapsed >= min_seconds:
                            break
                        if elapsed >= max_seconds:
                            break
            except Exception as exc:  # noqa: BLE001
                self._error = f"录音失败：{exc}"
            finally:
                self._active = False
                pcm = b"".join(frames)
                duration = len(pcm) / 2 / SAMPLE_RATE
                if self._error:
                    on_done(None, self._error)
                elif duration < 0.25:
                    on_done(None, "录音时间太短，请再试一次")
                elif not speech_started and auto_stop:
                    on_done(None, "没有检测到说话声，请靠近麦克风再说一次")
                else:
                    on_done(wav_from_pcm(pcm), "")

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()


# --------------------------------------------------------------------------
# 播放（Windows MCI，支持 wav / mp3，可停止与调音量）
# --------------------------------------------------------------------------

class AudioPlayer:
    _ALIAS = "dxa_audio"

    def __init__(self) -> None:
        self._winmm = None
        self._temp_files: list[str] = []
        self._lock = threading.Lock()
        self._opened = False
        if os.name == "nt":
            try:
                self._winmm = ctypes.windll.winmm
            except Exception:  # noqa: BLE001
                self._winmm = None

    def _mci(self, command: str) -> str:
        if not self._winmm:
            return ""
        buffer = ctypes.create_unicode_buffer(512)
        code = self._winmm.mciSendStringW(command, buffer, 511, None)
        if code != 0:
            error = ctypes.create_unicode_buffer(512)
            self._winmm.mciGetErrorStringW(code, error, 511)
            return error.value or f"mci error {code}"
        return ""

    def play(self, data: bytes, media_type: str = "audio/wav", volume: int = 70) -> bool:
        if not data:
            return False
        suffix = ".mp3" if ("mpeg" in media_type or "mp3" in media_type) else ".wav"
        if self._winmm:
            try:
                handle, path = tempfile.mkstemp(prefix="dxa-play-", suffix=suffix)
                with os.fdopen(handle, "wb") as file:
                    file.write(data)
                self._temp_files.append(path)
                with self._lock:
                    self.stop()
                    kind = "waveaudio" if suffix == ".wav" else "mpegvideo"
                    error = self._mci(f'open "{path}" type {kind} alias {self._ALIAS}')
                    if error:
                        kind = "mpegvideo"
                        error = self._mci(f'open "{path}" type {kind} alias {self._ALIAS}')
                    if error:
                        return self._fallback(data)
                    self._opened = True
                    self._mci(f"setaudio {self._ALIAS} volume to {max(0, min(100, volume)) * 10}")
                    self._mci(f"play {self._ALIAS}")
                return True
            except Exception:  # noqa: BLE001
                return self._fallback(data)
        return self._fallback(data)

    def _fallback(self, data: bytes) -> bool:
        if winsound is None:
            return False
        try:
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
            return True
        except Exception:  # noqa: BLE001
            return False

    def stop(self) -> None:
        if self._winmm and self._opened:
            self._mci(f"stop {self._ALIAS}")
            self._mci(f"close {self._ALIAS}")
            self._opened = False
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:  # noqa: BLE001
                pass

    def position(self) -> int:
        if not (self._winmm and self._opened):
            return 0
        buffer = ctypes.create_unicode_buffer(64)
        if self._winmm.mciSendStringW(f"status {self._ALIAS} position", buffer, 63, None) == 0:
            try:
                return int(buffer.value)
            except ValueError:
                return 0
        return 0

    def length(self) -> int:
        if not (self._winmm and self._opened):
            return 0
        buffer = ctypes.create_unicode_buffer(64)
        if self._winmm.mciSendStringW(f"status {self._ALIAS} length", buffer, 63, None) == 0:
            try:
                return int(buffer.value)
            except ValueError:
                return 0
        return 0

    def cleanup(self) -> None:
        self.stop()
        for path in self._temp_files:
            try:
                os.remove(path)
            except OSError:
                pass
        self._temp_files.clear()


# --------------------------------------------------------------------------
# 声纹特征（Goertzel 频带能量，轻量且无需第三方库）
# --------------------------------------------------------------------------

BANDS = (200, 320, 500, 800, 1250, 1900, 2800)


def _goertzel(pcm: bytes, freq: float, sample_rate: int = SAMPLE_RATE) -> float:
    count = len(pcm) // 2
    if count < 64:
        return 0.0
    samples = struct.unpack("<%dh" % count, pcm[:count * 2])
    step = max(1, count // 8000)  # 控制计算量
    samples = samples[::step]
    n = len(samples)
    k = int(0.5 + (n * freq) / sample_rate)
    omega = (2.0 * math.pi * k) / n
    coeff = 2.0 * math.cos(omega)
    s0 = s1 = s2 = 0.0
    for value in samples:
        s0 = value + coeff * s1 - s2
        s2, s1 = s1, s0
    power = s1 * s1 + s2 * s2 - coeff * s1 * s2
    return max(0.0, power)


def voiceprint_vector(wav_bytes: bytes) -> list[float]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as handle:
            pcm = handle.readframes(handle.getnframes())
            rate = handle.getframerate() or SAMPLE_RATE
    except Exception:  # noqa: BLE001
        return []
    energies = [_goertzel(pcm, freq, rate) for freq in BANDS]
    total = sum(energies) or 1.0
    return [round(value / total, 5) for value in energies]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1e-9
    nb = math.sqrt(sum(y * y for y in b)) or 1e-9
    return dot / (na * nb)
