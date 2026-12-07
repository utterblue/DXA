"""客户端音频能力：VAD 录音、WAV 处理、MCI 播放与轻量声纹特征。"""
from __future__ import annotations

import ctypes
import io
import math
import os
import queue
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


def _input_candidates(preferred=None):
    """按优先级生成 (设备索引, 采样率) 候选，尽量绕开坏掉的系统默认端点。"""
    seen = set()
    result = []

    def add(index, rate):
        key = (index, int(rate))
        if key not in seen and 0 < rate <= 192000:
            seen.add(key)
            result.append((index, int(rate)))

    if preferred is not None:
        add(preferred, SAMPLE_RATE)
    # 优先 WASAPI / DirectSound，绕开 MME 的 44.1kHz 假采样率
    if sd is not None:
        try:
            devices = sd.query_devices()
            hostapis = sd.query_hostapis()
            for index, dev in enumerate(devices):
                if dev.get("max_input_channels", 0) <= 0:
                    continue
                api = hostapis[dev["hostapi"]]["name"] if dev["hostapi"] < len(hostapis) else ""
                if "WASAPI" in api or "DirectSound" in api:
                    add(index, dev.get("default_samplerate") or SAMPLE_RATE)
            add(None, SAMPLE_RATE)
            for index, dev in enumerate(devices):
                if dev.get("max_input_channels", 0) > 0:
                    add(index, dev.get("default_samplerate") or SAMPLE_RATE)
        except Exception:  # noqa: BLE001
            add(None, SAMPLE_RATE)
    else:
        add(None, SAMPLE_RATE)
    return result


class Recorder:
    """录音器：callback + 队列模式，彻底避免阻塞 read() 导致的界面卡死。"""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._active = False
        self._result: Optional[bytes] = None
        self._error: str = ""
        self._level_cb: Optional[Callable[[float], None]] = None
        self._stream = None
        self._epoch = 0
        self._device = None
        self._open_timeout = 1.5

    @property
    def available(self) -> bool:
        return sd is not None

    @property
    def active(self) -> bool:
        return self._active

    def set_level_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        self._level_cb = callback

    def open(self, callback, device=None, open_timeout: float = 1.5):
        """探测首个能真正送出数据的 (stream, rate, index)，失败抛异常。"""
        if sd is None:
            raise RuntimeError("未安装 sounddevice，无法使用麦克风")
        self._device = device
        self._open_timeout = open_timeout
        deadline = time.time() + open_timeout
        errors = []
        for index, rate in _input_candidates(device):
            if self._stop.is_set() or time.time() >= deadline:
                break
            stream = None
            try:
                first = threading.Event()

                def cb(indata, frames, time_info, status):  # noqa: ANN001
                    callback(bytes(indata))
                    first.set()

                kwargs = dict(samplerate=rate, blocksize=BLOCK, channels=1,
                              dtype="int16", callback=cb)
                if index is not None:
                    kwargs["device"] = index
                stream = sd.RawInputStream(**kwargs)
                if first.wait(max(0.05, min(0.4, deadline - time.time()))):
                    return stream, rate, index
                errors.append("设备 %s @ %dHz 无数据" % (index, rate))
                stream.close()
            except Exception as exc:  # noqa: BLE001
                errors.append("设备 %s @ %dHz：%s" % (index, rate, str(exc)[:80]))
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
        if self._stop.is_set():
            raise RuntimeError("录音已取消")
        raise RuntimeError("没有可用的麦克风输入。已尝试：" + "；".join(errors[:4]))

    def start(self, on_done: Callable[[Optional[bytes], str], None],
              max_seconds: float = 15.0, silence_ms: int = 800,
              min_seconds: float = 0.4, auto_stop: bool = True,
              sensitivity: float = 1.0, device=None,
              open_timeout: float = 1.5) -> bool:
        if self._active:
            return False
        if sd is None:
            on_done(None, "未安装 sounddevice，无法使用麦克风")
            return False
        self._stop.clear()
        self._result = None
        self._error = ""
        self._active = True
        epoch = self._epoch

        def worker() -> None:
            frames: list[bytes] = []
            noise_samples: list[float] = []
            speech_started = False
            silence_blocks = 0
            silence_limit = max(1, int(silence_ms / 50))
            started_at = time.time()
            stream = None
            sample_rate = SAMPLE_RATE
            audio_queue: "queue.Queue[bytes]" = queue.Queue()

            def collect(pcm: bytes) -> None:
                audio_queue.put(pcm)

            try:
                stream, sample_rate, _index = self.open(collect, device, open_timeout)
                self._stream = stream
                last_data_at = time.time()
                with stream:
                    while not self._stop.is_set():
                        try:
                            pcm = audio_queue.get(timeout=0.1)
                        except queue.Empty:
                            # 设备长时间不送数据：主动退出，绝不无限等待
                            if time.time() - last_data_at > 2.0:
                                self._error = "麦克风已停止传输数据，请检查蓝牙耳机或换用其他麦克风"
                                break
                            continue
                        last_data_at = time.time()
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
                if not self._stop.is_set():
                    self._error = f"录音失败：{exc}"
            finally:
                self._stream = None
                self._active = False
                if stream is not None:
                    try:
                        stream.abort()
                    except Exception:  # noqa: BLE001
                        pass
                pcm = b"".join(frames)
                duration = len(pcm) / 2 / sample_rate
                if epoch != self._epoch:
                    return
                if self._error:
                    on_done(None, self._error)
                elif duration < 0.25 and self._stop.is_set():
                    on_done(None, "录音已停止（未捕获到音频）")
                elif duration < 0.25:
                    on_done(None, "录音时间太短，请再试一次")
                elif not speech_started and auto_stop and not self._stop.is_set():
                    on_done(None, "没有检测到说话声，请靠近麦克风再说一次")
                else:
                    on_done(wav_from_pcm(pcm, sample_rate), "")

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """立即打断并置停止标记，确保回调能回到界面线程。"""
        self._stop.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:  # noqa: BLE001
                pass

    def cancel(self) -> None:
        """作废当前会话：即使底层线程卡住，也不让它回调覆盖新状态。"""
        self._epoch += 1
        self.stop()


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
                # 播放结束即回收；MCI 仍占用当前文件，超出上限的旧文件可直接删除。
                while len(self._temp_files) > 3:
                    old = self._temp_files.pop(0)
                    try:
                        os.remove(old)
                    except OSError:  # noqa: BLE001
                        pass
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
