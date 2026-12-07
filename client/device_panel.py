"""从 dxa_client.py 拆出的界面面板逻辑，函数接收 DxaApp 实例作为 app。"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from tkinter import (
    BOTH, END, HORIZONTAL, LEFT, RIGHT, X, Button, Frame, Label,
    Scale, StringVar, messagebox, ttk,
)

import dialogs
import store
from api import ApiError

ACCENT = "#2563eb"
MUTED = "#6b7280"
CARD = "#ffffff"
DEV_TYPE_LABELS = {
    "light": "灯光", "ac": "空调", "purifier": "空气净化器", "robot": "扫地机器人",
    "tv": "电视", "curtain": "窗帘", "humidifier": "加湿器", "switch": "开关/插座",
    "fan": "风扇", "water_heater": "热水器", "speaker": "音箱",
}

def _build_devices(app) -> None:
    app.dev_view = Frame(app.body, bg=CARD)
    head = Frame(app.dev_view, bg=CARD)
    head.pack(fill=X, padx=14, pady=8)
    Label(head, text="局域网设备", bg=CARD, fg="#111827",
          font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)
    Label(head, text="双击行可开关设备", bg=CARD, fg=MUTED,
          font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=8)
    Button(head, text="扫码授权", relief="flat", bg="#eef2ff", fg=ACCENT, cursor="hand2",
           font=("Microsoft YaHei", 9), command=app.open_authorize).pack(side=RIGHT)
    Button(head, text="场景", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
           font=("Microsoft YaHei", 9),
           command=lambda: dialogs.open_scenes(app)).pack(side=RIGHT, padx=6)
    Button(head, text="刷新", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
           font=("Microsoft YaHei", 9), command=app.refresh_devices).pack(side=RIGHT, padx=6)

    columns = ("name", "room", "type", "state", "detail")
    app.dev_tree = ttk.Treeview(app.dev_view, columns=columns, show="headings", height=8)
    for key, label, width in (("name", "设备", 160), ("room", "房间", 80),
                              ("type", "类型", 80), ("state", "状态", 80),
                              ("detail", "参数", 240)):
        app.dev_tree.heading(key, text=label)
        app.dev_tree.column(key, width=width, anchor="w")
    app.dev_tree.pack(fill=BOTH, expand=True, padx=14)
    app.dev_tree.bind("<Double-1>", app.toggle_device)
    app.dev_tree.bind("<<TreeviewSelect>>", app.on_device_select)

    panel = Frame(app.dev_view, bg="#f8fafc", highlightbackground="#e5e7eb",
                  highlightthickness=1)
    panel.pack(fill=X, padx=14, pady=10)
    app.dev_name = Label(panel, text="请选择设备查看控制项", bg="#f8fafc", fg="#111827",
                          font=("Microsoft YaHei", 9, "bold"))
    app.dev_name.pack(anchor="w", padx=10, pady=(8, 4))

    row1 = Frame(panel, bg="#f8fafc")
    row1.pack(fill=X, padx=10, pady=2)
    app.switch_btn = Button(row1, text="开 / 关", relief="flat", bg="#eef2ff", fg=ACCENT,
                             font=("Microsoft YaHei", 9), cursor="hand2",
                             command=app.toggle_selected)
    app.switch_btn.pack(side=LEFT, ipady=2)

    app.bright_row = Frame(row1, bg="#f8fafc")
    Label(app.bright_row, text="亮度", bg="#f8fafc", fg=MUTED,
          font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
    app.bright_scale = Scale(app.bright_row, from_=1, to=100, orient=HORIZONTAL,
                              bg="#f8fafc", highlightthickness=0, length=140, showvalue=True,
                              command=app.set_brightness)
    app.bright_scale.pack(side=LEFT)
    app.bright_row.pack(side=LEFT)

    app.temp_row = Frame(row1, bg="#f8fafc")
    Label(app.temp_row, text="温度", bg="#f8fafc", fg=MUTED,
          font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
    Button(app.temp_row, text="－", relief="flat", bg="#f3f4f6", cursor="hand2",
           command=lambda: app.step_temperature(-1)).pack(side=LEFT)
    app.temp_label = Label(app.temp_row, text="--", bg="#f8fafc", fg="#111827",
                            font=("Microsoft YaHei", 9, "bold"), width=4)
    app.temp_label.pack(side=LEFT)
    Button(app.temp_row, text="＋", relief="flat", bg="#f3f4f6", cursor="hand2",
           command=lambda: app.step_temperature(1)).pack(side=LEFT)
    app.temp_row.pack(side=LEFT)

    app.mode_row = Frame(row1, bg="#f8fafc")
    Label(app.mode_row, text="模式", bg="#f8fafc", fg=MUTED,
          font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
    app.mode_box = ttk.Combobox(app.mode_row, values=[], width=8, state="readonly",
                                 font=("Microsoft YaHei", 9))
    app.mode_box.pack(side=LEFT)
    app.mode_box.bind("<<ComboboxSelected>>", app.on_mode_change)
    app.mode_row.pack(side=LEFT)


def refresh_devices(app) -> None:
    if not app.cfg.get("token"):
        app.refresh_device_tree_offline()
        return

    def worker() -> None:
        try:
            items = app.api.devices()
        except ApiError as exc:
            detail, status = str(exc), exc.status
            if status == 401:
                app.post(app._on_auth_expired)
                return

            def fallback(msg=detail) -> None:
                app.refresh_device_tree_offline()
                app._set_status(f"设备同步失败：{msg}", "#d97706")

            app.post(fallback)
            return
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"

            def fallback_unexpected(msg=detail) -> None:
                app.refresh_device_tree_offline()
                app._set_status(f"设备同步失败：{msg}", "#dc2626")

            app.post(fallback_unexpected)
            return
        store.cache_devices(app.cfg, items)
        store.save_config(app.cfg)
        app.local_devices = {d["id"]: d for d in items}
        app.post(lambda data=items: app._fill_device_tree(data))

    threading.Thread(target=worker, daemon=True).start()


def refresh_device_tree_offline(app) -> None:
    items = []
    for device_id, device in app.local_devices.items():
        state = device.get("state") or {}
        items.append({
            "id": device_id, "name": device.get("name", device_id),
            "room": device.get("room", ""), "type": device.get("type", ""),
            "on": device.get("on", False), "state": state,
            "online": device.get("online", True),
            "capabilities": device.get("capabilities", ["on_off"]),
            "status_text": "离线" if device.get("online") is False else "",
        })
    app._fill_device_tree(items)
    app.tab_dev.configure(text=f"设备 {len(items)}")


def _fill_device_tree(app, items: list[dict]) -> None:
    for row in app.dev_tree.get_children():
        app.dev_tree.delete(row)
    for item in items:
        state = item.get("state") or {}
        detail = []
        if state.get("on") is False:
            detail.append("关闭")
        if "brightness" in state:
            detail.append(f"亮度{state['brightness']}%")
        if "temperature" in state:
            detail.append(f"{state['temperature']}℃")
        if state.get("mode"):
            detail.append(str(state["mode"]))
        if "volume" in state:
            detail.append(f"音量{state['volume']}%")
        if "battery" in state:
            detail.append(f"电量{state['battery']}%")
        if not item.get("online", True):
            detail.append("离线")
        if item.get("source") == "ha":
            detail.append("HA 真实设备")
        elif item.get("source") == "demo":
            detail.append("演示")
        app.dev_tree.insert("", END, iid=item["id"], values=(
            item.get("name", item["id"]), item.get("room", ""),
            DEV_TYPE_LABELS.get(item.get("type", ""), item.get("type", "")),
            "开启" if state.get("on") else "关闭",
            " · ".join(detail)))
    app.tab_dev.configure(text=f"设备 {len(items)}")
    if app._selected_device and app.dev_tree.exists(app._selected_device):
        app.dev_tree.selection_set(app._selected_device)
        app.on_device_select()


def on_device_select(app, _event=None) -> None:
    selection = app.dev_tree.selection()
    if not selection:
        return
    device_id = selection[0]
    app._selected_device = device_id
    device = app.local_devices.get(device_id, {})
    state = device.get("state") or {}
    caps = device.get("capabilities") or ["on_off"]
    app.dev_name.configure(text=f"{device.get('name', device_id)}（{device.get('room', '')}）")
    app.bright_row.pack_forget()
    app.temp_row.pack_forget()
    app.mode_row.pack_forget()
    if "brightness" in caps:
        app.bright_scale.set(int(state.get("brightness", 50)))
        app.bright_row.pack(side=LEFT)
    if "temperature" in caps:
        app.temp_label.configure(text=str(state.get("temperature", "--")))
        app.temp_row.pack(side=LEFT)
    if "mode" in caps:
        app.mode_box.configure(values=device.get("modes") or [])
        app.mode_box.set(state.get("mode", ""))
        app.mode_row.pack(side=LEFT)


def toggle_selected(app) -> None:
    if not app._selected_device:
        messagebox.showinfo("提示", "请先选择设备")
        return
    device = app.local_devices.get(app._selected_device, {})
    action = "off" if (device.get("state") or {}).get("on") else "on"
    app._send_control(app._selected_device, action)


def toggle_device(app, _event=None) -> None:
    selection = app.dev_tree.selection()
    if not selection:
        return
    device = app.local_devices.get(selection[0], {})
    action = "off" if (device.get("state") or {}).get("on") else "on"
    app._send_control(selection[0], action)


def set_brightness(app, value) -> None:
    if not app._selected_device:
        return
    target = int(float(value))
    job = getattr(app, "_bright_job", None)
    if job:
        try:
            app.root.after_cancel(job)
        except Exception:  # noqa: BLE001
            pass
    app._bright_job = app.root.after(
        350, lambda: app._send_control(app._selected_device, "set", target))


def step_temperature(app, delta: int) -> None:
    if not app._selected_device:
        return
    current = app.local_devices.get(app._selected_device, {}).get("state", {}).get("temperature", 26)
    try:
        current = int(current)
    except (TypeError, ValueError):
        current = 26
    target = max(16, min(32, current + delta))
    app._send_control(app._selected_device, "set", target)


def on_mode_change(app, _event=None) -> None:
    if not app._selected_device:
        return
    mode = app.mode_box.get()
    if mode:
        app._send_control(app._selected_device, "set", mode)


def _send_control(app, device_id: str, action: str, value=None) -> None:
    if not app.cfg.get("token"):
        device = app.local_devices.setdefault(device_id, {"name": device_id, "state": {}})
        state = device.setdefault("state", {})
        state["on"] = action in ("on", "set")
        if isinstance(value, int):
            if "brightness" in state:
                state["brightness"] = value
            elif "volume" in state:
                state["volume"] = value
            elif "temperature" in state:
                state["temperature"] = value
        if isinstance(value, str):
            state["mode"] = value
        app.refresh_device_tree_offline()
        app._set_status("离线：已执行本地缓存设备指令", "#d97706")
        return

    def worker() -> None:
        try:
            app.api.control(device_id, action, value)
            app.api.report(device_id, action, "success", "客户端局域网执行")
        except ApiError as exc:
            detail, status = str(exc), exc.status
            if status == 401:
                app.post(app._on_auth_expired)
                return
            app.post(lambda msg=detail: messagebox.showerror("控制失败", msg))
            return
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            app.post(lambda msg=detail: messagebox.showerror("控制失败", msg))
            return
        app.post(app.refresh_devices)
        app.post(lambda: app._set_status("设备已响应", "#16a34a"))

    threading.Thread(target=worker, daemon=True).start()
