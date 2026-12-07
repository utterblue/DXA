"""录音停止防卡死与麦克风探测回归测试：用假的 PortAudio 后端，不依赖真实麦克风。

覆盖场景：
1. 打开成功必须显式调用 stream.start()（不 start 的表现是“打开成功但永远没有数据”，v1.6.0 以来的语音失败根因）；
2. stop() 会立刻中止底层流，工作线程不会卡在阻塞读取上；
3. 设备一直不送数据时，探测有总时限，录音线程能自行退出；
4. WASAPI 单声道被拒后自动改用原生声道数；
5. cancel() 让旧会话的回调失效，避免覆盖新的一次录音状态。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_DIR = ROOT / "client"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

import audio as client_audio  # noqa: E402


class FakeStream:
    """最小化的 RawInputStream 替身，记录 start/abort/close。"""

    def __init__(self, factory: "FakeSoundDevice", send_data: bool, channels: int = 1):
        self.factory = factory
        self.channels = channels
        self.active = False
        self.started = False
        self.aborted = False
        self.closed = False
        factory.opened.append(self)
        self._send_data = send_data

    def start(self) -> None:
        self.started = True
        self.active = True
        if self._send_data:
            def emit() -> None:
                time.sleep(0.015)
                try:
                    self.factory.callback(b"\x00\x00" * 800 * self.channels, 800, None, None)
                except Exception:  # noqa: BLE001 - 测试替身不应让线程炸掉
                    pass
            threading.Thread(target=emit, daemon=True).start()

    def abort(self) -> None:
        self.aborted = True
        self.active = False

    def close(self) -> None:
        self.closed = True
        self.active = False


class FakeSoundDevice:
    def __init__(self, send_data: bool = True, devices: int = 2,
                 mic_channels: int = 1, reject_mono: bool = False):
        self.send_data = send_data
        self.devices = devices
        self.mic_channels = mic_channels
        self.reject_mono = reject_mono
        self.opened: list[FakeStream] = []
        self.callback = None
        self.default = type("Default", (), {"device": [0, 0], "hostapi": 0})()

    def query_devices(self, device=None):
        if device is not None:
            return {"name": "麦克风阵列（测试）", "max_input_channels": self.mic_channels,
                    "default_samplerate": 44100.0, "hostapi": 0}
        return [
            {"name": "麦克风阵列（测试）",
             "max_input_channels": self.mic_channels if i == 0 else 0,
             "hostapi": 0, "default_samplerate": 44100 if i == 0 else 48000}
            for i in range(self.devices)
        ]

    def query_hostapis(self, index=None):
        info = {"name": "Windows WASAPI", "default_input_device": 0}
        return info if index is not None else [info]

    def check_input_settings(self, device=None, samplerate=None, channels=1, dtype=None):
        if self.reject_mono and channels == 1:
            raise ValueError("Invalid number of channels [PaErrorCode -9998]")

    def RawInputStream(self, **kwargs):  # noqa: N802 - 模拟 sounddevice API
        self.callback = kwargs.get("callback")
        return FakeStream(self, self.send_data, int(kwargs.get("channels", 1)))


def test_stream_is_explicitly_started(monkeypatch) -> None:
    """根因回归：不调用 stream.start() 时 PortAudio 永远不回调，语音会一直“无数据”。"""
    fake = FakeSoundDevice(send_data=True)
    monkeypatch.setattr(client_audio, "sd", fake)
    recorder = client_audio.Recorder()
    frames: list[bytes] = []
    stream, rate, index = recorder.open(frames.append, open_timeout=1.0)
    try:
        assert fake.opened[0].started, "打开后必须显式 start()"
        time.sleep(0.1)
        assert frames, "start() 之后应当收到音频数据"
        assert rate == 44100
        assert index == 0
    finally:
        stream.close()


def test_wasapi_rejects_mono_then_uses_native_channels(monkeypatch) -> None:
    fake = FakeSoundDevice(send_data=True, mic_channels=4, reject_mono=True)
    monkeypatch.setattr(client_audio, "sd", fake)
    recorder = client_audio.Recorder()
    frames: list[bytes] = []
    stream, _rate, _index = recorder.open(frames.append, open_timeout=2.0)
    try:
        assert stream.channels == 4, "单声道被拒后应改用设备原生声道数"
        time.sleep(0.1)
        assert frames, "多声道数据应先降混成单声道再交给录音器"
        assert len(frames[0]) == 800 * 2, "每块只保留第 0 声道"
    finally:
        stream.close()


def test_stop_aborts_stream_and_returns_promptly(monkeypatch) -> None:
    fake = FakeSoundDevice(send_data=True)
    monkeypatch.setattr(client_audio, "sd", fake)
    recorder = client_audio.Recorder()
    done = threading.Event()
    result: dict = {}

    def on_done(wav, error):
        result["wav"], result["error"] = wav, error
        done.set()

    assert recorder.start(on_done, max_seconds=20, open_timeout=0.5)
    # 等第一帧数据进入队列，确保流已经打开
    deadline = time.time() + 2
    while not fake.opened and time.time() < deadline:
        time.sleep(0.01)
    assert fake.opened, "录音流未能打开"

    started = time.time()
    recorder.stop()
    assert done.wait(1.5), "stop() 后回调应在 1.5 秒内返回"
    assert time.time() - started < 1.5
    assert fake.opened[0].aborted or fake.opened[0].closed
    assert not recorder.active


def test_no_data_device_exits_within_total_timeout(monkeypatch) -> None:
    fake = FakeSoundDevice(send_data=False)
    monkeypatch.setattr(client_audio, "sd", fake)
    recorder = client_audio.Recorder()
    done = threading.Event()
    result: dict = {}

    def on_done(wav, error):
        result["wav"], result["error"] = wav, error
        done.set()

    started = time.time()
    assert recorder.start(on_done, max_seconds=20, open_timeout=0.25)
    assert done.wait(2.0), "无数据设备必须在总时限内退出"
    assert time.time() - started < 2.0
    assert result["wav"] is None
    assert result["error"]
    assert "没有可用的麦克风" in result["error"]
    assert recorder.last_diagnostic, "失败时应给出可排查的诊断信息"


def test_cancel_invalidates_stale_callback(monkeypatch) -> None:
    fake = FakeSoundDevice(send_data=True)
    monkeypatch.setattr(client_audio, "sd", fake)
    recorder = client_audio.Recorder()
    calls: list[str] = []

    def on_done(wav, error):
        calls.append(error or "wav")

    assert recorder.start(on_done, max_seconds=20, open_timeout=0.5)
    deadline = time.time() + 2
    while not fake.opened and time.time() < deadline:
        time.sleep(0.01)
    recorder.cancel()
    time.sleep(0.4)
    assert calls == [], "作废会话的回调不应再影响界面状态"
    assert recorder._epoch >= 1
