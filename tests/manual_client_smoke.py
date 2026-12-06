"""客户端联调脚本（需本地服务端运行 + 图形会话）。

用法：python tests/manual_client_smoke.py [服务端地址]
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

CLIENT_DIR = Path(__file__).resolve().parents[1] / "client"
sys.path.insert(0, str(CLIENT_DIR))

import store  # noqa: E402

store.CONFIG_PATH = Path(tempfile.mkdtemp(prefix="dxa-client-")) / "client.json"

import dialogs  # noqa: E402
import dxa_client  # noqa: E402

dialogs.open_login = lambda app: None
dialogs.open_setup = lambda app, force=False: None

SERVER = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def pump(root, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        root.update()
        time.sleep(0.02)


def chat_text(app) -> str:
    return app.chat_text.get("1.0", "end")


def wait_for(predicate, root, timeout: float = 20.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        root.update()
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    root = dxa_client.Tk()
    root.geometry("820x580+2400+200")
    app = dxa_client.DxaApp(root)
    app.cfg["server"] = SERVER
    app.rebuild_api()

    username = "smoke" + str(int(time.time()))[-6:]
    result = app.api.register(username, "secret123", "secret123")
    app.on_login(result)
    pump(root, 2.0)
    print("登录状态：", app.status_online.cget("text"), "| 账号：", app.account_label.cget("text"))
    assert "在线" in app.status_online.cget("text"), "登录后应显示在线"

    app._ask("现在几点了")
    assert wait_for(lambda: "DXA：" in chat_text(app), root), "问答未返回"
    pump(root, 0.5)
    print("问答输出：", chat_text(app).strip().splitlines()[-2:])

    app._ask("把客厅空调调到 25 度")
    assert wait_for(lambda: chat_text(app).count("DXA：") >= 2, root), "设备指令未返回"
    pump(root, 1.0)
    devices = app.api.devices()
    ac = next(d for d in devices if d["id"] == "ac-living")
    print("空调状态：", ac["state"])
    assert ac["state"]["temperature"] == 25, "设备状态未更新"

    app.switch_tab("devices")
    pump(root, 1.0)
    rows = app.dev_tree.get_children()
    print("设备列表行数：", len(rows))
    assert len(rows) >= 5

    app.switch_tab("reminders")
    app.api.create_reminder("10 分钟后提醒我喝水")
    app.refresh_reminders()
    pump(root, 1.0)
    print("提醒行数：", len(app.rem_tree.get_children()))

    # 对话框构造检查（不阻塞等待用户操作）
    app.switch_tab("chat")
    for opener in (dialogs.open_settings, dialogs.open_reminders, dialogs.open_skills,
                   dialogs.open_scenes, dialogs.open_history, dialogs.open_voiceprints):
        try:
            opener(app)
            pump(root, 0.3)
            for child in list(root.winfo_children()):
                if isinstance(child, dxa_client.Toplevel):
                    child.destroy()
        except Exception as exc:  # noqa: BLE001
            print("对话框异常：", opener.__name__, exc)
            raise

    app.hide_to_tray()
    pump(root, 0.8)
    print("隐藏后窗口状态：", root.state(), "| 托盘：", app.tray_icon is not None)
    app.show_window()
    pump(root, 0.5)
    print("恢复后窗口状态：", root.state())

    app.quit_app()
    print("客户端联调通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
