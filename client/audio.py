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
DEFAULT_OPEN_TIMEOUT = 5.0  # 打开麦克风的总预算：设备多时逐个试，别过早放弃
ATTEMPT_TIMEOUT = 0.9  # 单个候选最长等待首帧时间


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


def list_input_devices() -> list[dict]:
    """列出系统音频输入端点，供自动探测与「麦克风自检」共用。"""
    if sd is None:
        return []
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:  # noqa: BLE001
        return []
    result: list[dict] = []
    for index, dev in enumerate(devices):
        try:
            channels = int(dev.get("max_input_channels", 0) or 0)
        except (TypeError, ValueError):
            channels = 0
        if channels <= 0:
            continue
        api = ""
        try:
            if dev.get("hostapi", 0) < len(hostapis):
                api = str(hostapis[dev["hostapi"]]["name"])
        except Exception:  # noqa: BLE001
            api = ""
        try:
            rate = int(dev.get("default_samplerate") or SAMPLE_RATE)
        except (TypeError, ValueError):
            rate = SAMPLE_RATE
        result.append({"index": index, "name": str(dev.get("name", "")),
                       "api": api, "channels": channels, "rate": rate})
    return result


def _device_name(index) -> str:
    if index is None:
        return "系统默认输入"
    try:
        return str(sd.query_devices(index).get("name", "")) or f"设备 {index}"
    except Exception:  # noqa: BLE001
        return f"设备 {index}"


def _first_channel(pcm: bytes, channels: int) -> bytes:
    """多声道数据只取第 0 声道，后续 RMS / 识别才按单声道处理。"""
    if channels <= 1:
        return pcm
    step = 2 * channels
    return b"".join(pcm[i:i + 2] for i in range(0, len(pcm) - 1, step))


def _input_candidates(preferred=None):
    """按命中概率排序生成 (设备索引, 采样率, 声道) 候选。

    顺序：指定设备 → 系统默认输入 → MME → DirectSound → WASAPI/WDM-KS。
    同一设备按「设备默认采样率 / 16k / 48k / 44.1k」依次尝试；
    WASAPI 共享模式要求原生声道数，故单声道失败后补一次原生声道。
    """
    devices = list_input_devices()
    if not devices:
        return [(None, SAMPLE_RATE, 1)]

    default_in = None
    try:
        default_in = sd.default.device[0]
    except Exception:  # noqa: BLE001
        default_in = None
    if not isinstance(default_in, int) or default_in < 0:
        try:
            default_in = sd.query_hostapis(sd.default.hostapi)["default_input_device"]
        except Exception:  # noqa: BLE001
            default_in = None

    def rank(dev: dict) -> int:
        if preferred is not None and dev["index"] == preferred:
            return 0
        if dev["index"] == default_in:
            return 1
        if "MME" in dev["api"]:
            return 2
        if "DirectSound" in dev["api"]:
            return 3
        if "WASAPI" in dev["api"]:
            return 4
        return 5

    seen: set = set()
    ordered: list[tuple] = []
    for dev in sorted(devices, key=lambda d: (rank(d), d["index"])):
        rates: list[int] = []
        for rate in (dev["rate"], SAMPLE_RATE, 48000, 44100):
            if 8000 <= rate <= 192000 and rate not in rates:
                rates.append(int(rate))
        chans = [1]
        if dev["channels"] > 1 and ("WASAPI" in dev["api"] or "WDM-KS" in dev["api"]):
            chans.append(dev["channels"])
        for rate in rates:
            for ch in chans:
                key = (dev["index"], rate, ch)
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(key)
    # 不指定设备（PortAudio 默认端点）兜底
    for rate in (SAMPLE_RATE, 48000, 44100):
        key = (None, rate, 1)
        if key not in seen:
            seen.add(key)
            ordered.append(key)
    return ordered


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
        self._open_timeout = DEFAULT_OPEN_TIMEOUT
        self.last_diagnostic: str = ""
        self.active_label: str = ""

    @property
    def available(self) -> bool:
        return sd is not None

    @property
    def active(self) -> bool:
        return self._active

    def set_level_callback(self, callback: Optional[Callable[[float], None]]) -> None:
        self._level_cb = callback

    def _try_stream(self, index, rate, channels, callback, wait: float):
        """打开单个候选端点，拿到首帧即成功。返回 (成功, stream, 说明)。"""
        name = _device_name(index)
        tag = f"{name} @{int(rate)}Hz/{channels}ch"
        try:
            sd.check_input_settings(device=index, samplerate=rate,
                                    channels=channels, dtype="int16")
        except Exception as exc:  # noqa: BLE001
            return False, None, f"{tag}：端点不支持（{str(exc)[:60]}）"
        first = threading.Event()

        def cb(indata, frames, time_info, status):  # noqa: ANN001
            try:
                callback(_first_channel(bytes(indata), channels))
            finally:
                first.set()

        stream = None
        try:
            stream = sd.RawInputStream(samplerate=rate, blocksize=BLOCK, channels=channels,
                                       dtype="int16", callback=cb,
                                       **({"device": index} if index is not None else {}))
            # 关键：sounddevice 的流不会自动开始，不 start() 只会“打开成功但没有数据”
            if not getattr(stream, "active", False):
                stream.start()
            # 分小段轮询，stop() 能立刻打断，不会卡满整段等待
            deadline = time.time() + wait
            while time.time() < deadline:
                if self._stop.is_set():
                    break
                if first.wait(min(0.05, max(0.01, deadline - time.time()))):
                    return True, stream, tag
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
            return False, None, f"{tag}：能打开但没有音频数据"
        except Exception as exc:  # noqa: BLE001
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
            return False, None, f"{tag}：{str(exc)[:70]}"

    def open(self, callback, device=None, open_timeout: float = DEFAULT_OPEN_TIMEOUT):
        """逐个探测候选端点，返回首个真正送出音频的 (stream, rate, index)。"""
        if sd is None:
            raise RuntimeError("未安装 sounddevice，无法使用麦克风")
        self._device = device
        self._open_timeout = open_timeout
        self.active_label = ""
        deadline = time.time() + max(1.0, open_timeout)
        errors: list[str] = []
        attempts = 0
        for index, rate, channels in _input_candidates(device):
            if self._stop.is_set():
                break
            remaining = deadline - time.time()
            if remaining <= 0.1 or attempts >= 16:
                break
            attempts += 1
            ok, stream, detail = self._try_stream(
                index, rate, channels, callback, min(ATTEMPT_TIMEOUT, remaining))
            if ok:
                self.active_label = detail
                self.last_diagnostic = ""
                return stream, rate, index
            errors.append(detail)
        if self._stop.is_set():
            raise RuntimeError("录音已取消")
        raise RuntimeError(self._failure_message(errors))

    def _failure_message(self, errors: list[str]) -> str:
        """状态栏放一句话，完整清单存进 last_diagnostic 供聊天区展示。"""
        devices = list_input_devices()
        details = "；".join(errors[:4]) if errors else "所有候选端点均无法打开"
        self.last_diagnostic = (
            "麦克风诊断\n"
            f"· 系统输入设备 {len(devices)} 个："
            + ("、".join(f"{d['index']}. {d['name']}（{d['api']}，{d['channels']}ch，"
                         f"{d['rate']}Hz）" for d in devices) or "无") + "\n"
            + f"· 已尝试 {len(errors)} 个端点：{details}\n"
            "· 排查建议：① Windows 设置 → 隐私和安全性 → 麦克风，打开「允许桌面应用访问麦克风」；"
            "② 蓝牙耳机先在系统里连好并设为默认输入；③ 打开「设置 → 麦克风自检」手动选定可用设备后重试。")
        if not devices:
            return "未检测到麦克风：系统里没有任何音频输入设备，请接入麦克风或耳机后重试"
        return (f"没有可用的麦克风输入（{len(devices)} 个输入端点都未成功）"
                f"：{errors[0] if errors else ''}；详见聊天区诊断")

    def start(self, on_done: Callable[[Optional[bytes], str], None],
              max_seconds: float = 15.0, silence_ms: int = 800,
              min_seconds: float = 0.4, auto_stop: bool = True,
              sensitivity: float = 1.0, device=None,
              open_timeout: float = DEFAULT_OPEN_TIMEOUT) -> bool:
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
                # 流已在 open() 内 start()，这里只消费队列，结束后统一 abort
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
