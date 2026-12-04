#!/usr/bin/env python3
"""DXA Windows 桌面客户端（Tkinter 单文件版）。

功能对齐任务书：多用户登录、首次配置、桌面置顶、按钮/快捷键录音、
语音+文字同步回答、局域网设备控制、历史记录、设置与离线降级。

依赖：Python 3.10+ 标准库即可运行；可选 sounddevice / keyboard 增强录音与全局热键。
"""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from datetime import datetime
from pathlib import Path
from tkinter import (
    BooleanVar, Checkbutton, Entry, Frame, Label, Menu, Message, StringVar, Toplevel,
    Tk, Text, Button, END, DISABLED, NORMAL, W, E,
)
from tkinter import messagebox, ttk

try:
    import sounddevice as sd  # type: ignore
except Exception:  # noqa: BLE001
    sd = None

try:
    import keyboard  # type: ignore
except Exception:  # noqa: BLE001
    keyboard = None

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

CONFIG_PATH = Path.home() / ".dxa" / "client.json"
DEFAULT_SERVER = "http://127.0.0.1:8000"


class ApiError(Exception):
    pass


def request_json(base: str, path: str, method: str = "GET", data: dict | None = None,
                 token: str | None = None) -> dict:
    url = base.rstrip("/") + path
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except json.JSONDecodeError:
            pass
        raise ApiError(str(detail)) from exc
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"无法连接服务端：{exc}") from exc


def request_bytes(base: str, path: str, token: str | None = None) -> bytes:
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(base.rstrip("/") + path, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read()


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "server": DEFAULT_SERVER, "token": "", "refresh_token": "", "user": None,
        "city": "北京", "language": "zh-CN", "voice": "标准女声", "topmost": True,
        "setup_done": False, "hotkey": "Alt+V", "wake_word": "小爱同学",
    }


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def record_wav(seconds: float = 1.5) -> bytes | None:
    """可选本地录音；未安装 sounddevice 时返回 None，由调用方走模拟输入。"""
    if sd is None:
        return None
    try:
        data = sd.rec(int(seconds * 16_000), samplerate=16_000, channels=1, dtype="int16")
        sd.wait()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16_000)
            wav.writeframes(data.tobytes())
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


class DxaApp:
    def __init__(self, root: Tk):
        self.root = root
        self.cfg = load_config()
        self.listening = False
        self.local_devices = {
            "light-living": {"name": "客厅主灯", "room": "客厅", "on": True},
            "ac-living": {"name": "客厅空调", "room": "客厅", "on": True},
            "air-bedroom": {"name": "空气净化器", "room": "卧室", "on": True},
            "robot-living": {"name": "扫地机器人", "room": "客厅", "on": False},
            "tv-living": {"name": "小米电视", "room": "客厅", "on": False},
        }
        root.title("小爱桌面助手 · DXA")
        root.geometry("760x540")
        root.minsize(640, 460)
        root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        root.configure(bg="#f4f6fb")
        self._build_ui()
        self._bind_hotkeys()
        if not self.cfg.get("token"):
            self.root.after(300, self.show_login)

    # ---------- UI ----------
    def _build_ui(self) -> None:
        r = self.root
        self.card = Frame(r, bg="#ffffff", highlightbackground="#e5e7eb", highlightthickness=1)
        self.card.pack(fill="both", expand=True, padx=16, pady=12)

        title = Frame(self.card, bg="#f8fafc", height=38)
        title.pack(fill="x")
        title.pack_propagate(False)
        Label(title, text="DXA", bg="#2563eb", fg="white", font=("Microsoft YaHei", 9, "bold")).pack(
            side="left", padx=(10, 6), pady=8)
        Label(title, text="小爱桌面助手", bg="#f8fafc", fg="#1f2937", font=("Microsoft YaHei", 10, "bold")).pack(side="left")
        self.tab_chat = Button(title, text="对话", relief="flat", bg="#eff6ff", fg="#2563eb",
                               font=("Microsoft YaHei", 10, "bold"), command=lambda: self.switch_tab("chat"))
        self.tab_dev = Button(title, text="设备 5", relief="flat", bg="#f8fafc", fg="#6b7280",
                              font=("Microsoft YaHei", 10), command=lambda: self.switch_tab("devices"))
        self.tab_chat.pack(side="left", padx=(26, 2), pady=5)
        self.tab_dev.pack(side="left", padx=2, pady=5)
        self.pin_btn = Button(title, text="置顶", relief="flat", bg="#eff6ff", fg="#2563eb",
                              font=("Microsoft YaHei", 9), command=self.toggle_topmost)
        self.pin_btn.pack(side="right", padx=6)
        Button(title, text="×", relief="flat", fg="#9ca3af", bg="#f8fafc", command=r.destroy).pack(side="right", padx=(2, 8))

        self.body = Frame(self.card, bg="#ffffff")
        self.body.pack(fill="both", expand=True)

        # 对话视图
        self.chat_view = Frame(self.body, bg="#ffffff")
        self.chat = Text(self.chat_view, wrap="word", relief="flat", bg="#ffffff", fg="#1f2937",
                         font=("Microsoft YaHei", 10), padx=14, pady=10)
        self.chat.pack(fill="both", expand=True)
        self.chat.tag_config("user", foreground="#374151")
        self.chat.tag_config("ai", foreground="#1d4ed8")
        self.chat.tag_config("meta", foreground="#9ca3af")
        composer = Frame(self.chat_view, bg="#ffffff", height=50)
        composer.pack(fill="x", padx=14, pady=(0, 8))
        composer.pack_propagate(False)
        self.mic_btn = Button(composer, text="🎤", width=3, relief="solid", bg="#f8fafc",
                              font=("Segoe UI Emoji", 12), command=self.start_listening)
        self.mic_btn.pack(side="left", padx=(0, 8), ipady=2)
        self.entry = Entry(composer, relief="solid", font=("Microsoft YaHei", 10))
        self.entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.entry.bind("<Return>", lambda _: self.send_text())
        Button(composer, text="发送", bg="#2563eb", fg="white", relief="flat",
               font=("Microsoft YaHei", 10, "bold"), command=self.send_text).pack(side="left", padx=(8, 0), ipady=4)

        # 设备视图
        self.dev_view = Frame(self.body, bg="#ffffff")
        Label(self.dev_view, text="局域网设备（点击行切换开关）", bg="#ffffff", fg="#6b7280",
              font=("Microsoft YaHei", 10), anchor=W).pack(fill="x", padx=14, pady=8)
        cols = ("name", "room", "state")
        self.dev_tree = ttk.Treeview(self.dev_view, columns=cols, show="headings", height=9)
        for key, text, width in (("name", "设备", 180), ("room", "房间", 120), ("state", "状态", 100)):
            self.dev_tree.heading(key, text=text)
            self.dev_tree.column(key, width=width, anchor=W)
        self.dev_tree.pack(fill="both", expand=True, padx=14)
        self.dev_tree.bind("<Double-1>", self.toggle_device)
        Button(self.dev_view, text="刷新设备", command=self.refresh_devices,
               font=("Microsoft YaHei", 9)).pack(anchor=E, padx=14, pady=8)

        # 状态栏（四栏，第二栏为聆听提示）
        status = Frame(self.card, bg="#fafbfc", height=26)
        status.pack(fill="x")
        status.pack_propagate(False)
        self.status_online = Label(status, text="● 离线", bg="#fafbfc", fg="#dc2626", font=("Microsoft YaHei", 8), width=21, anchor=W)
        self.status_hint = Label(status, text="点击左侧麦克风或按 Alt+V 说话", bg="#fafbfc", fg="#6b7280", font=("Microsoft YaHei", 8), anchor=W)
        self.status_city = Label(status, text=self.cfg.get("city", "北京"), bg="#fafbfc", fg="#6b7280", font=("Microsoft YaHei", 8), width=12, anchor=E)
        self.status_online.pack(side="left", padx=10)
        self.status_hint.pack(side="left", fill="x", expand=True)
        self.status_city.pack(side="left", padx=6)
        more = Button(status, text="更多 ▾", relief="flat", bg="#fafbfc", fg="#4b5563", font=("Microsoft YaHei", 8), command=self.show_more)
        more.pack(side="right", padx=6)
        self.menu = Menu(r, tearoff=0)
        self.menu.add_command(label="登录与配置", command=self.show_login)
        self.menu.add_command(label="历史记录", command=self.show_history)
        self.menu.add_command(label="设置", command=self.show_settings)
        self.menu.add_separator()
        self.menu.add_command(label="退出", command=r.destroy)

        self.switch_tab("chat")
        self.append("meta", f"{self.cfg.get('city')} · {self.cfg.get('voice')} · "
                            f"{'已登录' if self.cfg.get('token') else '未登录'}\n")
        if self.cfg.get("token"):
            self.check_health()

    def show_more(self) -> None:
        try:
            self.menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            self.menu.grab_release()

    def switch_tab(self, name: str) -> None:
        chat_on = name == "chat"
        self.chat_view.pack(fill="both", expand=True) if chat_on else self.chat_view.pack_forget()
        self.dev_view.pack(fill="both", expand=True) if not chat_on else self.dev_view.pack_forget()
        self.tab_chat.configure(bg="#eff6ff" if chat_on else "#f8fafc", fg="#2563eb" if chat_on else "#6b7280")
        self.tab_dev.configure(bg="#eff6ff" if not chat_on else "#f8fafc", fg="#2563eb" if not chat_on else "#6b7280")
        if not chat_on:
            self.refresh_devices()

    def toggle_topmost(self) -> None:
        self.cfg["topmost"] = not bool(self.cfg.get("topmost", True))
        self.root.attributes("-topmost", self.cfg["topmost"])
        self.pin_btn.configure(bg="#eff6ff" if self.cfg["topmost"] else "#f8fafc",
                               fg="#2563eb" if self.cfg["topmost"] else "#6b7280")
        save_config(self.cfg)

    def append(self, tag: str, text: str) -> None:
        self.chat.insert(END, text, tag)
        self.chat.see(END)

    # ---------- 登录与配置 ----------
    def show_login(self) -> None:
        win = Toplevel(self.root)
        win.title("登录 DXA")
        win.geometry("360x310")
        win.transient(self.root)
        win.resizable(False, False)
        Label(win, text="账号", font=("Microsoft YaHei", 10)).pack(anchor=W, padx=24, pady=(20, 2))
        user_e = Entry(win, font=("Microsoft YaHei", 10))
        user_e.pack(fill="x", padx=24, ipady=4)
        Label(win, text="密码", font=("Microsoft YaHei", 10)).pack(anchor=W, padx=24, pady=(10, 2))
        pwd_e = Entry(win, show="*", font=("Microsoft YaHei", 10))
        pwd_e.pack(fill="x", padx=24, ipady=4)
        Label(win, text="服务端地址", font=("Microsoft YaHei", 10)).pack(anchor=W, padx=24, pady=(10, 2))
        server_e = Entry(win, font=("Microsoft YaHei", 10))
        server_e.insert(0, self.cfg.get("server", DEFAULT_SERVER))
        server_e.pack(fill="x", padx=24, ipady=4)

        def do_login(register: bool = False) -> None:
            self.cfg["server"] = server_e.get().strip() or DEFAULT_SERVER
            path = "/api/v1/auth/register" if register else "/api/v1/auth/login"
            try:
                res = request_json(self.cfg["server"], path, "POST",
                                   {"username": user_e.get().strip(), "password": pwd_e.get()})
            except ApiError as exc:
                messagebox.showerror("登录失败", str(exc), parent=win)
                return
            self.cfg["token"] = res["access_token"]
            self.cfg["refresh_token"] = res.get("refresh_token", "")
            self.cfg["user"] = res.get("user")
            save_config(self.cfg)
            self.status_online.configure(text="● 在线 · 服务端已连接", fg="#16a34a")
            win.destroy()
            if not self.cfg.get("setup_done"):
                self.show_setup()
            self.check_health()
            self.append("meta", f"\n已登录：{res['user']['username']}\n")

        Button(win, text="登录", width=12, bg="#2563eb", fg="white", relief="flat",
               command=do_login).pack(side="left", padx=(24, 8), pady=18)
        Button(win, text="注册新账号", width=12, relief="groove",
               command=lambda: do_login(True)).pack(side="left", pady=18)

    def show_setup(self) -> None:
        win = Toplevel(self.root)
        win.title("首次登录配置")
        win.geometry("400x330")
        win.transient(self.root)
        Label(win, text="基本信息（用于时间、天气与语音偏好）", font=("Microsoft YaHei", 11, "bold")).pack(anchor=W, padx=22, pady=(18, 12))
        Label(win, text="所在城市", font=("Microsoft YaHei", 10)).pack(anchor=W, padx=22)
        city_e = Entry(win, font=("Microsoft YaHei", 10)); city_e.insert(0, self.cfg.get("city", "北京")); city_e.pack(fill="x", padx=22, ipady=4)
        Label(win, text="语言 / 音色", font=("Microsoft YaHei", 10)).pack(anchor=W, padx=22, pady=(10, 0))
        row = Frame(win); row.pack(fill="x", padx=22)
        lang_e = Entry(row, width=14, font=("Microsoft YaHei", 10)); lang_e.insert(0, self.cfg.get("language", "zh-CN")); lang_e.pack(side="left")
        voice_e = Entry(row, font=("Microsoft YaHei", 10)); voice_e.insert(0, self.cfg.get("voice", "标准女声")); voice_e.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)
        top_var = BooleanVar(value=bool(self.cfg.get("topmost", True)))
        Checkbutton(win, text="窗口始终置顶", variable=top_var, font=("Microsoft YaHei", 10)).pack(anchor=W, padx=20, pady=10)
        code_e = Entry(win, font=("Microsoft YaHei", 10)); code_e.pack(fill="x", padx=22, ipady=4)
        code_e.insert(0, "DEMO-QR-2026")
        Label(win, text="小米扫码授权：已显示模拟二维码，直接使用演示授权码即可", fg="#6b7280",
              font=("Microsoft YaHei", 9)).pack(anchor=W, padx=22, pady=4)

        def finish() -> None:
            self.cfg.update({
                "city": city_e.get().strip() or "北京", "language": lang_e.get().strip() or "zh-CN",
                "voice": voice_e.get().strip() or "标准女声", "topmost": top_var.get(), "setup_done": True,
            })
            self.root.attributes("-topmost", self.cfg["topmost"])
            self.status_city.configure(text=self.cfg["city"])
            save_config(self.cfg)
            try:
                request_json(self.cfg["server"], "/api/v1/user/profile", "PUT", {
                    "city": self.cfg["city"], "language": self.cfg["language"],
                    "voice": self.cfg["voice"], "topmost": self.cfg["topmost"],
                }, self.cfg["token"])
            except ApiError:
                pass
            try:
                request_json(self.cfg["server"], "/api/v1/device/auth", "POST", {"code": code_e.get()}, self.cfg["token"])
            except ApiError as exc:
                self.append("meta", f"\n设备授权失败：{exc}\n")
            win.destroy()

        Button(win, text="完成配置", bg="#2563eb", fg="white", relief="flat", command=finish).pack(pady=14)

    # ---------- 对话主流程 ----------
    def check_health(self) -> None:
        def worker() -> None:
            try:
                request_json(self.cfg["server"], "/healthz")
                self.status_online.configure(text="● 在线 · 服务端已连接", fg="#16a34a")
            except ApiError:
                self.status_online.configure(text="● 离线 · 本地降级可用", fg="#d97706")
        threading.Thread(target=worker, daemon=True).start()

    def send_text(self) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, END)
        self.ask_server(text)

    def start_listening(self) -> None:
        if self.listening:
            return
        self.listening = True
        self.mic_btn.configure(bg="#dc2626", fg="white")
        self.status_hint.configure(text="正在聆听…", fg="#dc2626")
        self.root.update()

        def worker() -> None:
            wav = record_wav(1.5)
            text = "把空调调到 26 度"
            if wav:
                try:
                    text = request_json(self.cfg["server"], "/api/v1/voice/recognize", "POST", token=self.cfg["token"]).get("text") or text
                except ApiError:
                    pass
            self.root.after(0, self._stop_listening)
            self.root.after(0, lambda: self.ask_server(text))

        threading.Thread(target=worker, daemon=True).start()

    def _stop_listening(self) -> None:
        self.listening = False
        self.mic_btn.configure(bg="#f8fafc", fg="#000000")
        self.status_hint.configure(text="点击左侧麦克风或按 Alt+V 说话", fg="#6b7280")

    def ask_server(self, text: str) -> None:
        self.append("user", f"我：{text}\n")
        try:
            res = request_json(self.cfg["server"], "/api/v1/assistant/query", "POST",
                               {"text": text, "source": "voice"}, self.cfg["token"])
            answer = res["text"]
            self.append("ai", f"DXA：{answer}\n  [{res['intent']} · {res['latency_ms']}ms]\n")
            if res.get("need_local_device_control"):
                self._control_from_text(text)
            self._play_audio(res.get("audio_url"))
        except ApiError as exc:
            answer = self._offline_answer(text, exc)
            self.append("ai", f"DXA（离线降级）：{answer}\n")

    def _offline_answer(self, text: str, exc: ApiError) -> str:
        if any(k in text for k in ("时间", "几点", "日期")):
            return datetime.now().strftime("%Y-%m-%d %H:%M")
        if any(k in text for k in ("打开", "关闭", "调到", "空调", "灯")):
            self._control_from_text(text)
            return "已执行本地缓存设备指令（离线）。"
        return f"服务端不可用：{exc}。本地仅支持时间与已缓存设备控制。"

    def _control_from_text(self, text: str) -> None:
        device_id = "ac-living" if "空调" in text else "light-living"
        action = "off" if "关闭" in text else "on"
        device = self.local_devices.get(device_id, {})
        device["on"] = action == "on"
        detail = f"本地设备 {device.get('name', device_id)} → {'开启' if device['on'] else '关闭'}"
        self.append("meta", f"{detail}\n")
        try:
            request_json(self.cfg["server"], "/api/v1/device/report", "POST", {
                "device_id": device_id, "action": action, "status": "success", "detail": detail,
            }, self.cfg["token"])
        except ApiError:
            pass

    def _play_audio(self, path: str | None) -> None:
        if not path or winsound is None:
            return
        def worker() -> None:
            try:
                data = request_bytes(self.cfg["server"], path, self.cfg["token"])
                winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=worker, daemon=True).start()

    # ---------- 设备 ----------
    def refresh_devices(self) -> None:
        for item in self.dev_tree.get_children():
            self.dev_tree.delete(item)
        try:
            devices = request_json(self.cfg["server"], "/api/v1/device/list", token=self.cfg["token"])
            for d in devices:
                self.local_devices[d["id"]] = {"name": d["name"], "room": d["room"], "on": d.get("on", False)}
        except ApiError:
            devices = [dict(id=k, **v) for k, v in self.local_devices.items()]
        for d in devices:
            state = "开启" if d.get("on") else "关闭"
            if d.get("status") == "离线":
                state = "离线"
            self.dev_tree.insert("", END, values=(d.get("name"), d.get("room"), state), iid=d["id"])

    def toggle_device(self, _=None) -> None:
        selection = self.dev_tree.selection()
        if not selection:
            return
        device_id = selection[0]
        old = self.local_devices.get(device_id, {}).get("on", False)
        action = "off" if old else "on"
        if self.cfg.get("token"):
            try:
                request_json(self.cfg["server"], "/api/v1/device/control", "POST",
                             {"device_id": device_id, "action": action}, self.cfg["token"])
            except ApiError as exc:
                messagebox.showwarning("控制失败", str(exc))
                return
        self.local_devices[device_id]["on"] = not old
        self.refresh_devices()

    # ---------- 历史与设置 ----------
    def show_history(self) -> None:
        win = Toplevel(self.root); win.title("历史记录"); win.geometry("620x380")
        box = Text(win, wrap="word", font=("Consolas", 10))
        box.pack(fill="both", expand=True, padx=10, pady=10)
        try:
            rows = request_json(self.cfg["server"], "/api/v1/history?limit=50", token=self.cfg["token"])
            for row in rows:
                box.insert(END, f"{row['created_at']} | {row['intent']} | {row['recognized_text'][:40]} | "
                                f"{row['status']} | {row['latency_ms']}ms\n")
        except ApiError as exc:
            box.insert(END, f"读取失败：{exc}\n")

    def show_settings(self) -> None:
        win = Toplevel(self.root); win.title("设置"); win.geometry("380x330")
        fields = {}
        for label, key in (("所在城市", "city"), ("语言", "language"), ("音色", "voice"),
                           ("唤醒词", "wake_word"), ("快捷键", "hotkey")):
            Label(win, text=label, font=("Microsoft YaHei", 10)).pack(anchor=W, padx=22, pady=(10, 2))
            e = Entry(win, font=("Microsoft YaHei", 10)); e.insert(0, str(self.cfg.get(key, "")))
            e.pack(fill="x", padx=22, ipady=4); fields[key] = e
        top_var = BooleanVar(value=bool(self.cfg.get("topmost")))
        Checkbutton(win, text="桌面置顶", variable=top_var, font=("Microsoft YaHei", 10)).pack(anchor=W, padx=20, pady=10)

        def save() -> None:
            for key, entry in fields.items():
                self.cfg[key] = entry.get().strip()
            self.cfg["topmost"] = top_var.get()
            self.root.attributes("-topmost", self.cfg["topmost"])
            self.status_city.configure(text=self.cfg["city"])
            save_config(self.cfg)
            try:
                request_json(self.cfg["server"], "/api/v1/user/profile", "PUT", {
                    "city": self.cfg["city"], "language": self.cfg["language"],
                    "voice": self.cfg["voice"], "topmost": self.cfg["topmost"],
                }, self.cfg["token"])
            except ApiError:
                pass
            win.destroy()

        Button(win, text="保存", bg="#2563eb", fg="white", relief="flat", command=save).pack(pady=14)

    def _bind_hotkeys(self) -> None:
        self.root.bind("<Alt-v>", lambda _: self.start_listening())
        if keyboard:
            def global_hotkey() -> None:
                keyboard.add_hotkey("alt+v", lambda: self.root.after(0, self.start_listening))
            threading.Thread(target=global_hotkey, daemon=True).start()


def main() -> None:
    root = Tk()
    DxaApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
