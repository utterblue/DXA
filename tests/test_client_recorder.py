"""录音停止防卡死回归测试：用假的 PortAudio 后端，不依赖真实麦克风。

覆盖三个场景：
1. stop() 会立刻中止底层流，工作线程不会卡在阻塞读取上；
2. 设备一直不送数据时，探测有总时限，录音线程能自行退出；
3. cancel() 让旧会话的回调失效，避免覆盖新的一次录音状态。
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
    """最小化的 RawInputStream 替身，记录 open/abort/close。"""

    def __init__(self, factory: "FakeSoundDevice", send_data: bool):
        self.factory = factory
        self.aborted = False
        self.closed = False
        factory.opened.append(self)
        if send_data:
            def emit() -> None:
                time.sleep(0.015)
                try:
                    self.factory.callback(b"\x00\x00" * 800, 800, None, None)
                except Exception:  # noqa: BLE001 - 测试替身不应让线程炸掉
                    pass
            threading.Thread(target=emit, daemon=True).start()

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def abort(self) -> None:
        self.aborted = True

    def close(self) -> None:
        self.closed = True


class FakeSoundDevice:
    def __init__(self, send_data: bool = True, devices: int = 2):
        self.send_data = send_data
        self.devices = devices
        self.opened: list[FakeStream] = []
        self.callback = None

    def query_devices(self) -> list[dict]:
        return [
            {"max_input_channels": 1 if i == 0 else 0, "hostapi": 0,
             "default_samplerate": 44100 if i == 0 else 48000}
            for i in range(self.devices)
        ]

    def query_hostapis(self) -> list[dict]:
        return [{"name": "WASAPI"}]

    def RawInputStream(self, **kwargs):  # noqa: N802 - 模拟 sounddevice API
        self.callback = kwargs.get("callback")
        return FakeStream(self, self.send_data)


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
