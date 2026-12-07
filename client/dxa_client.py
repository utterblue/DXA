#!/usr/bin/env python3
"""DXA Windows 桌面客户端（Tkinter）。

功能对齐《软件开发任务书》客户端章节：
多用户/手机验证码登录、多账号切换、首次配置、桌面置顶与托盘、VAD 录音与
超时保护、语音文字同步反馈、打断与重播、局域网设备控制、历史、离线降级、
自定义唤醒词与免打扰、声纹档案、提醒备忘与媒体控制。
"""
from __future__ import annotations

import queue
import random
import sys
import webbrowser
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from tkinter import (
    BOTH, END, HORIZONTAL, LEFT, RIGHT, X, Button, Frame, Label, Menu, Scale,
    StringVar, Text, Tk, Toplevel, messagebox, ttk,
)

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import audio  # noqa: E402
import dialogs  # noqa: E402
import hotkeys  # noqa: E402
import media  # noqa: E402
import store  # noqa: E402
from api import ApiClient, ApiError  # noqa: E402

try:
    import keyboard  # type: ignore
except Exception:  # noqa: BLE001
    keyboard = None

try:
    import winsound  # type: ignore
except Exception:  # noqa: BLE001
    winsound = None

try:
    import pystray  # type: ignore
    from PIL import Image, ImageDraw  # type: ignore
except Exception:  # noqa: BLE001
    pystray = None
    Image = ImageDraw = None

CLIENT_VERSION = "1.5.1"
ACCENT = "#2563eb"
MUTED = "#6b7280"
BG = "#f4f6fb"
CARD = "#ffffff"

INTENT_LABEL = {
    "time": "时间", "calendar": "日历", "weather": "天气", "calculate": "计算",
    "convert": "换算", "translate": "翻译", "device": "设备", "device_status": "设备状态",
    "scene": "场景", "reminder": "提醒", "memo": "备忘", "media": "媒体",
    "traffic": "路况", "restriction": "限行", "find_phone": "找手机",
    "encyclopedia": "百科", "qa": "问答", "custom_skill": "技能", "wake": "唤醒",
}


DEV_TYPE_LABELS = {
    "light": "灯光", "ac": "空调", "purifier": "空气净化器", "robot": "扫地机器人",
    "tv": "电视", "curtain": "窗帘", "humidifier": "加湿器", "switch": "开关/插座",
    "fan": "风扇", "water_heater": "热水器", "speaker": "音箱",
}


class DxaApp:
    def __init__(self, root: Tk):
        self.root = root
        self.cfg = store.load_config()
        self.api = ApiClient(self.cfg.get("server", store.DEFAULT_SERVER),
                             self.cfg.get("token", ""), self.cfg.get("refresh_token", ""),
                             on_credentials=self._store_tokens)
        self.recorder = audio.Recorder()
        self.wake_recorder = audio.Recorder()  # 唤醒检测专用，避免与手动录音互相 stop
        self.media = media.MediaPlayer(self.cfg.get("volume", 60), on_change=self._on_media_change)
        self.local_devices: dict[str, dict] = dict(store.cached_device_map(self.cfg))
        self.history: list[dict] = []
        self.conversation_id = self.cfg.get("conversation_id", "")
        self.last_answer = ""
        self.last_log_id = ""
        self.listening = False
        self._listen_epoch = 0
        self.speaking = False
        self.tray_icon = None
        self._quitting = False
        self._wake_thread: threading.Thread | None = None
        self._wake_running = False
        self._wake_paused = False
        self._wake_pause_until = 0.0
        self._wake_hit_at = 0.0
        self._mic_epoch = 0
        self._hotkey_handle = None
        self._tk_hotkey_seq = ""
        self.hotkey_ok = True
        self._speak_done = threading.Event()
        self._speak_done.set()
        self._profile_synced_at = 0.0
        self._reminder_seen: set[str] = set()
        self._selected_device: str = ""
        self._ui_queue: "queue.Queue" = queue.Queue()
        self.caps: dict = {}
        self.tts_ready: bool | None = None

        root.title(f"小爱桌面助手 · DXA v{CLIENT_VERSION}")
        root.geometry("820x580")
        root.minsize(700, 500)
        root.configure(bg=BG)
        root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self._bind_hotkeys()
        self.apply_local_prefs(initial=True)

        self.recorder.set_level_callback(self._on_level)
        if self.cfg.get("token"):
            self.check_health()
            # 启动、联网后就与服务端资料对齐（城市/区县编码），网页端改过城市也能同步回本机
            self._sync_profile_background(notify=True)
        else:
            self.root.after(300, lambda: dialogs.open_login(self))
        self._poll_reminders()
        self._poll_health()
        self._drain_ui_queue()

    # ------------------------------------------------------------------
    # 基础状态
    # ------------------------------------------------------------------
    def save(self) -> None:
        self.cfg["conversation_id"] = self.conversation_id
        self.cfg["volume"] = self.media.volume
        store.save_config(self.cfg)

    def _store_tokens(self, token: str, refresh: str) -> None:
        self.cfg["token"] = token
        self.cfg["refresh_token"] = refresh
        store.update_active_account(self.cfg)

    def rebuild_api(self) -> None:
        self.api = ApiClient(self.cfg.get("server", store.DEFAULT_SERVER),
                             self.cfg.get("token", ""), self.cfg.get("refresh_token", ""),
                             on_credentials=self._store_tokens)

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_hint.configure(text=text, fg=color)

    def post(self, callback) -> None:
        """把 UI 更新投递到主线程执行（工作线程禁止直接操作 Tk）。"""
        self._ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:  # noqa: BLE001
                pass
        self.root.after(40, self._drain_ui_queue)

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        self.card = Frame(root, bg=CARD, highlightbackground="#e5e7eb", highlightthickness=1)
        self.card.pack(fill=BOTH, expand=True, padx=14, pady=12)

        title = Frame(self.card, bg="#f8fafc", height=42)
        title.pack(fill=X)
        title.pack_propagate(False)
        Label(title, text="DXA", bg=ACCENT, fg="white",
              font=("Microsoft YaHei", 9, "bold")).pack(side=LEFT, padx=(10, 6), pady=9)
        Label(title, text="小爱桌面助手", bg="#f8fafc", fg="#1f2937",
              font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)

        self.tab_chat = Button(title, text="对话", relief="flat", bg="#eff6ff", fg=ACCENT,
                               font=("Microsoft YaHei", 10, "bold"), cursor="hand2",
                               command=lambda: self.switch_tab("chat"))
        self.tab_dev = Button(title, text="设备", relief="flat", bg="#f8fafc", fg=MUTED,
                              font=("Microsoft YaHei", 10), cursor="hand2",
                              command=lambda: self.switch_tab("devices"))
        self.tab_rem = Button(title, text="提醒", relief="flat", bg="#f8fafc", fg=MUTED,
                              font=("Microsoft YaHei", 10), cursor="hand2",
                              command=lambda: self.switch_tab("reminders"))
        for tab in (self.tab_chat, self.tab_dev, self.tab_rem):
            tab.pack(side=LEFT, padx=2, pady=6)
        self.tab_chat.pack_configure(padx=(26, 2))

        self.pin_btn = Button(title, text="置顶", relief="flat", bg="#eff6ff", fg=ACCENT,
                              font=("Microsoft YaHei", 9), cursor="hand2",
                              command=self.toggle_topmost)
        self.pin_btn.pack(side=RIGHT, padx=8)
        self.account_label = Label(title, text=self._account_text(), bg="#f8fafc", fg=MUTED,
                                   font=("Microsoft YaHei", 8))
        self.account_label.pack(side=RIGHT, padx=4)

        self.body = Frame(self.card, bg=CARD)
        self.body.pack(fill=BOTH, expand=True)

        self.status_bar = Frame(self.card, bg="#fafbfc", height=28)
        self.status_bar.pack(side="bottom", fill=X, before=self.body)
        self.status_bar.pack_propagate(False)
        self.status_online = Label(self.status_bar, text="● 离线", bg="#fafbfc", fg="#dc2626",
                                   font=("Microsoft YaHei", 8), anchor="w", width=22)
        self.status_online.pack(side=LEFT, padx=10)
        self.status_hint = Label(self.status_bar, text="点击麦克风或按快捷键说话", bg="#fafbfc",
                                 fg=MUTED, font=("Microsoft YaHei", 8), anchor="w")
        self.status_hint.pack(side=LEFT, fill=X, expand=True)
        self.status_dnd = Label(self.status_bar, text="", bg="#fafbfc", fg="#d97706",
                                font=("Microsoft YaHei", 8))
        self.status_dnd.pack(side=LEFT, padx=4)
        self.status_city = Label(self.status_bar, text=self.cfg.get("city", "北京"), bg="#fafbfc",
                                 fg=MUTED, font=("Microsoft YaHei", 8), width=13, anchor="e")
        self.status_city.pack(side=LEFT, padx=4)
        Button(self.status_bar, text="更多 ▾", relief="flat", bg="#fafbfc", fg="#4b5563",
               font=("Microsoft YaHei", 8), cursor="hand2",
               command=self.show_more).pack(side=RIGHT, padx=6)

        self._build_chat()
        self._build_devices()
        self._build_reminders()
        self._build_menu()
        self.switch_tab("chat")

    def _account_text(self) -> str:
        user = self.cfg.get("user") or {}
        name = user.get("username") or "未登录"
        return f"👤 {name}"

    def _build_chat(self) -> None:
        self.chat_view = Frame(self.body, bg=CARD)
        # 底部区域先占位，再让对话区扩展，避免 Text 请求高度把输入区挤没。
        self.bottom = Frame(self.chat_view, bg=CARD)
        self.bottom.pack(side="bottom", fill=X)

        self.media_bar = Frame(self.bottom, bg="#f8fafc", height=38)
        self.media_bar.pack(fill=X, padx=16)
        self.media_bar.pack_propagate(False)
        Button(self.media_bar, text="⏮", relief="flat", bg="#f8fafc", cursor="hand2",
               command=self.media_prev).pack(side=LEFT, padx=(2, 0))
        self.media_play_btn = Button(self.media_bar, text="▶", relief="flat", bg="#f8fafc",
                                     cursor="hand2", command=self.media_toggle)
        self.media_play_btn.pack(side=LEFT)
        Button(self.media_bar, text="⏭", relief="flat", bg="#f8fafc", cursor="hand2",
               command=self.media_next).pack(side=LEFT)
        self.media_label = Label(self.media_bar, text="未选择音乐目录", bg="#f8fafc", fg=MUTED,
                                 font=("Microsoft YaHei", 8), anchor="w")
        self.media_label.pack(side=LEFT, padx=8, fill=X, expand=True)
        Label(self.media_bar, text="音量", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT)
        self.volume_scale = Scale(self.media_bar, from_=0, to=100, orient=HORIZONTAL,
                                  bg="#f8fafc", highlightthickness=0, length=90, showvalue=False,
                                  command=self.media_volume)
        self.volume_scale.set(self.cfg.get("volume", 60))
        self.volume_scale.pack(side=LEFT, padx=(2, 6))

        self.suggest_row = Frame(self.bottom, bg=CARD)
        self.suggest_row.pack(side="top", fill=X, padx=16, pady=(2, 0), before=self.media_bar)
        self._render_suggestions(["现在几点了", "今天天气怎么样", "把客厅空调调到 26 度", "设置 7 点闹钟"])

        composer = Frame(self.bottom, bg=CARD, height=54)
        composer.pack(fill=X, padx=16, pady=(6, 10))
        composer.pack_propagate(False)
        self.composer = composer
        self.mic_btn = Button(composer, text="🎤", width=3, relief="solid", bg="#f8fafc",
                              font=("Segoe UI Emoji", 12), cursor="hand2",
                              command=self.toggle_listening)
        self.mic_btn.pack(side=LEFT, padx=(0, 8), ipady=2)
        self.entry = ttk.Entry(composer, font=("Microsoft YaHei", 10))
        self.entry.pack(side=LEFT, fill=X, expand=True, ipady=5)
        self.entry.bind("<Return>", lambda _: self.send_text())
        self.send_btn = Button(composer, text="发送", bg=ACCENT, fg="white", relief="flat",
                              font=("Microsoft YaHei", 10, "bold"), cursor="hand2",
                              command=self.send_text)
        self.send_btn.pack(side=LEFT, padx=(8, 0), ipady=4)
        self.stop_btn = Button(composer, text="停止", relief="flat", bg="#f3f4f6", fg="#374151",
                               font=("Microsoft YaHei", 9), cursor="hand2",
                               command=self.stop_speaking)
        self.stop_btn.pack(side=LEFT, padx=(6, 0), ipady=4)
        self.replay_btn = Button(composer, text="重播", relief="flat", bg="#f3f4f6", fg="#374151",
                                 font=("Microsoft YaHei", 9), cursor="hand2",
                                 command=self.replay_last)
        self.replay_btn.pack(side=LEFT, padx=(4, 0), ipady=4)

        self.chat_text = Text(self.chat_view, wrap="word", relief="flat", bg=CARD, fg="#1f2937",
                              font=("Microsoft YaHei", 10), padx=16, pady=12, spacing1=2,
                              spacing3=6, state="disabled", cursor="arrow")
        self.chat_text.pack(fill=BOTH, expand=True)
        for tag, color in (("user", "#111827"), ("ai", "#1d4ed8"), ("meta", "#9ca3af")):
            self.chat_text.tag_config(tag, foreground=color)
        self.chat_text.tag_config("intent", foreground="#059669", font=("Microsoft YaHei", 8))
        self.chat_text.tag_config("speaker", foreground="#b45309", font=("Microsoft YaHei", 8))

    def _build_devices(self) -> None:
        self.dev_view = Frame(self.body, bg=CARD)
        head = Frame(self.dev_view, bg=CARD)
        head.pack(fill=X, padx=14, pady=8)
        Label(head, text="局域网设备", bg=CARD, fg="#111827",
              font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)
        Label(head, text="双击行可开关设备", bg=CARD, fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=8)
        Button(head, text="扫码授权", relief="flat", bg="#eef2ff", fg=ACCENT, cursor="hand2",
               font=("Microsoft YaHei", 9), command=self.open_authorize).pack(side=RIGHT)
        Button(head, text="场景", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
               font=("Microsoft YaHei", 9),
               command=lambda: dialogs.open_scenes(self)).pack(side=RIGHT, padx=6)
        Button(head, text="刷新", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
               font=("Microsoft YaHei", 9), command=self.refresh_devices).pack(side=RIGHT, padx=6)

        columns = ("name", "room", "type", "state", "detail")
        self.dev_tree = ttk.Treeview(self.dev_view, columns=columns, show="headings", height=8)
        for key, label, width in (("name", "设备", 160), ("room", "房间", 80),
                                  ("type", "类型", 80), ("state", "状态", 80),
                                  ("detail", "参数", 240)):
            self.dev_tree.heading(key, text=label)
            self.dev_tree.column(key, width=width, anchor="w")
        self.dev_tree.pack(fill=BOTH, expand=True, padx=14)
        self.dev_tree.bind("<Double-1>", self.toggle_device)
        self.dev_tree.bind("<<TreeviewSelect>>", self.on_device_select)

        panel = Frame(self.dev_view, bg="#f8fafc", highlightbackground="#e5e7eb",
                      highlightthickness=1)
        panel.pack(fill=X, padx=14, pady=10)
        self.dev_name = Label(panel, text="请选择设备查看控制项", bg="#f8fafc", fg="#111827",
                              font=("Microsoft YaHei", 9, "bold"))
        self.dev_name.pack(anchor="w", padx=10, pady=(8, 4))

        row1 = Frame(panel, bg="#f8fafc")
        row1.pack(fill=X, padx=10, pady=2)
        self.switch_btn = Button(row1, text="开 / 关", relief="flat", bg="#eef2ff", fg=ACCENT,
                                 font=("Microsoft YaHei", 9), cursor="hand2",
                                 command=self.toggle_selected)
        self.switch_btn.pack(side=LEFT, ipady=2)

        self.bright_row = Frame(row1, bg="#f8fafc")
        Label(self.bright_row, text="亮度", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
        self.bright_scale = Scale(self.bright_row, from_=1, to=100, orient=HORIZONTAL,
                                  bg="#f8fafc", highlightthickness=0, length=140, showvalue=True,
                                  command=self.set_brightness)
        self.bright_scale.pack(side=LEFT)
        self.bright_row.pack(side=LEFT)

        self.temp_row = Frame(row1, bg="#f8fafc")
        Label(self.temp_row, text="温度", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
        Button(self.temp_row, text="－", relief="flat", bg="#f3f4f6", cursor="hand2",
               command=lambda: self.step_temperature(-1)).pack(side=LEFT)
        self.temp_label = Label(self.temp_row, text="--", bg="#f8fafc", fg="#111827",
                                font=("Microsoft YaHei", 9, "bold"), width=4)
        self.temp_label.pack(side=LEFT)
        Button(self.temp_row, text="＋", relief="flat", bg="#f3f4f6", cursor="hand2",
               command=lambda: self.step_temperature(1)).pack(side=LEFT)
        self.temp_row.pack(side=LEFT)

        self.mode_row = Frame(row1, bg="#f8fafc")
        Label(self.mode_row, text="模式", bg="#f8fafc", fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT, padx=(16, 4))
        self.mode_box = ttk.Combobox(self.mode_row, values=[], width=8, state="readonly",
                                     font=("Microsoft YaHei", 9))
        self.mode_box.pack(side=LEFT)
        self.mode_box.bind("<<ComboboxSelected>>", self.on_mode_change)
        self.mode_row.pack(side=LEFT)

    def _build_reminders(self) -> None:
        self.rem_view = Frame(self.body, bg=CARD)
        head = Frame(self.rem_view, bg=CARD)
        head.pack(fill=X, padx=14, pady=8)
        Label(head, text="提醒与备忘", bg=CARD, fg="#111827",
              font=("Microsoft YaHei", 10, "bold")).pack(side=LEFT)
        Button(head, text="管理", relief="flat", bg="#eef2ff", fg=ACCENT, cursor="hand2",
               font=("Microsoft YaHei", 9),
               command=lambda: dialogs.open_reminders(self)).pack(side=RIGHT)
        Button(head, text="刷新", relief="flat", bg="#f3f4f6", fg="#374151", cursor="hand2",
               font=("Microsoft YaHei", 9), command=self.refresh_reminders).pack(side=RIGHT, padx=6)

        self.rem_tree = ttk.Treeview(self.rem_view, columns=("kind", "text", "due", "status"),
                                     show="headings", height=8)
        for key, label, width in (("kind", "类型", 80), ("text", "内容", 300),
                                  ("due", "时间", 150), ("status", "状态", 80)):
            self.rem_tree.heading(key, text=label)
            self.rem_tree.column(key, width=width, anchor="w")
        self.rem_tree.pack(fill=BOTH, expand=True, padx=14)

        add_row = Frame(self.rem_view, bg=CARD)
        add_row.pack(fill=X, padx=14, pady=10)
        self.rem_entry = ttk.Entry(add_row, font=("Microsoft YaHei", 9))
        self.rem_entry.pack(side=LEFT, fill=X, expand=True, ipady=4)
        self.rem_entry.insert(0, "10 分钟后提醒我喝水")
        Button(add_row, text="添加提醒", bg=ACCENT, fg="white", relief="flat", cursor="hand2",
               font=("Microsoft YaHei", 9), command=self.add_reminder).pack(side=LEFT, padx=6, ipady=3)
        Button(add_row, text="完成/删除", relief="flat", bg="#f3f4f6", fg="#374151",
               cursor="hand2", font=("Microsoft YaHei", 9),
               command=self.remove_reminder).pack(side=LEFT, ipady=3)

        memo_head = Frame(self.rem_view, bg=CARD)
        memo_head.pack(fill=X, padx=14, pady=(4, 2))
        Label(memo_head, text="城市与状态", bg=CARD, fg=MUTED,
              font=("Microsoft YaHei", 8)).pack(side=LEFT)
        self.rem_stats = Label(memo_head, text="", bg=CARD, fg=MUTED,
                               font=("Microsoft YaHei", 8))
        self.rem_stats.pack(side=LEFT, padx=8)

    def _build_menu(self) -> None:
        self.menu = Menu(self.root, tearoff=0)
        self.menu.add_command(label="对话 / 历史", command=lambda: dialogs.open_history(self))
        self.menu.add_command(label="自定义技能", command=lambda: dialogs.open_skills(self))
        self.menu.add_command(label="提醒与备忘", command=lambda: dialogs.open_reminders(self))
        self.menu.add_command(label="场景联动", command=lambda: dialogs.open_scenes(self))
        self.menu.add_command(label="设备授权", command=self.open_authorize)
        self.menu.add_command(label="打开 Web 控制台", command=self.open_web_console)
        self.menu.add_separator()
        self.menu.add_command(label="登录与账号", command=lambda: dialogs.open_login(self))
        self.menu.add_command(label="设置", command=lambda: dialogs.open_settings(self))
        self.menu.add_command(label="清空当前对话", command=self.clear_chat)
        self.menu.add_separator()
        self.menu.add_command(label="上一回答：有帮助", command=lambda: self.feedback(True))
        self.menu.add_command(label="上一回答：没帮助", command=lambda: self.feedback(False))
        self.menu.add_separator()
        self.menu.add_command(label="退出登录 / 切换账号", command=self.logout)
        self.menu.add_command(label="隐藏到系统托盘", command=self.hide_to_tray)
        self.menu.add_command(label="退出 DXA", command=self.quit_app)

    # ------------------------------------------------------------------
    # 页签与状态栏
    # ------------------------------------------------------------------
    def switch_tab(self, name: str) -> None:
        for view in (self.chat_view, self.dev_view, self.rem_view):
            view.pack_forget()
        target = {"chat": self.chat_view, "devices": self.dev_view,
                  "reminders": self.rem_view}[name]
        target.pack(fill=BOTH, expand=True)
        for tab, key in ((self.tab_chat, "chat"), (self.tab_dev, "devices"),
                         (self.tab_rem, "reminders")):
            active = key == name
            tab.configure(bg="#eff6ff" if active else "#f8fafc",
                          fg=ACCENT if active else MUTED)
        if name == "devices":
            self.refresh_devices()
        elif name == "reminders":
            self.refresh_reminders()

    def show_more(self) -> None:
        try:
            self.menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            self.menu.grab_release()

    def append(self, tag: str, text: str) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.insert(END, text, tag)
        self.chat_text.see(END)
        self.chat_text.configure(state="disabled")

    def clear_chat(self) -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", END)
        self.chat_text.configure(state="disabled")
        self.history.clear()
        self.conversation_id = ""
        self.save()
        self.append("meta", "已清空当前对话。\n")

    # ------------------------------------------------------------------
    # 登录 / 账号
    # ------------------------------------------------------------------
    def on_login(self, result: dict) -> None:
        self.cfg["token"] = result.get("access_token", "")
        self.cfg["refresh_token"] = result.get("refresh_token", "")
        self.cfg["user"] = result.get("user") or {}
        self.rebuild_api()
        self.sync_profile()
        store.remember_account(self.cfg)
        self.save()
        self.apply_local_prefs()
        self.account_label.configure(text=self._account_text())
        self.status_online.configure(text="● 在线 · 已连接", fg="#16a34a")
        self.history.clear()
        self.conversation_id = ""
        name = (result.get("user") or {}).get("username", "")
        self.append("meta", f"\n已登录：{name}\n")
        if not self.cfg.get("setup_done"):
            dialogs.open_setup(self)
        self.refresh_devices()
        self.check_health()
        self._sync_media_dir()

    PROFILE_KEYS = ("city", "city_code", "language", "voice", "wake_word",
                    "hotkey", "dnd_start", "dnd_end", "child_mode")

    def _sync_profile_background(self, notify: bool = False) -> None:
        threading.Thread(target=self._sync_profile_safe, args=(notify,), daemon=True).start()

    def _sync_profile_safe(self, notify: bool = False) -> None:
        """后台双向同步：先上传本机待同步修改，再拉取服务端最新资料。"""
        try:
            if self.cfg.get("profile_dirty") and not self._push_pending_profile():
                return
            changed = self.sync_profile()
        except Exception:  # noqa: BLE001 - 后台同步失败不影响使用
            return
        if changed:
            self.post(self.apply_local_prefs)
            self.post(self.save)
            if notify:
                self.post(lambda: self._announce_profile_sync(changed))
        self._profile_synced_at = time.time()

    def _apply_profile_fields(self, profile: dict) -> dict:
        changed: dict = {}
        for key in self.PROFILE_KEYS:
            if key in profile and profile[key] is not None:
                value = profile[key]
                if self.cfg.get(key) != value:
                    changed[key] = value
                self.cfg[key] = value
        if profile.get("common_places") is not None \
                and profile["common_places"] != self.cfg.get("common_places"):
            changed["common_places"] = profile["common_places"]
            self.cfg["common_places"] = profile["common_places"]
        return changed

    def sync_profile(self) -> dict:
        """拉取账号资料（城市含区县编码），返回发生变化的字段。"""
        if not self.cfg.get("token"):
            return {}
        if self.cfg.get("profile_dirty") and not self._push_pending_profile():
            # 本机有未上传的修改且暂时传不上去时，不能用服务端旧值覆盖
            return {}
        try:
            profile = self.api.profile()
        except Exception:  # noqa: BLE001 - 资料同步失败不影响使用
            return {}
        changed = self._apply_profile_fields(profile)
        self.cfg["profile_dirty"] = False
        self._profile_synced_at = time.time()
        return changed

    def pull_profile_quick(self, timeout: float = 4.0) -> bool:
        """打开设置前同步拉一次资料，保证对话框显示服务端最新城市与偏好。"""
        if not self.cfg.get("token"):
            return False
        if self.cfg.get("profile_dirty") and not self._push_pending_profile():
            return False
        try:
            profile = self.api.profile(timeout=timeout)
        except Exception:  # noqa: BLE001 - 离线时继续用本机缓存
            return False
        changed = self._apply_profile_fields(profile)
        if changed:
            self.cfg["profile_dirty"] = False
            self.save()
            self.apply_local_prefs()
        return True

    def _push_pending_profile(self) -> bool:
        """把离线期间在本机改过的资料补传服务端。"""
        if not self.cfg.get("token"):
            return False
        payload = {
            "city": self.cfg.get("city", ""),
            "city_code": self.cfg.get("city_code", ""),
            "common_places": self.cfg.get("common_places") or [],
            "language": self.cfg.get("language", "zh-CN"),
            "voice": self.cfg.get("voice", "标准女声"),
            "wake_word": self.cfg.get("wake_word", "小爱同学"),
            "hotkey": self.cfg.get("hotkey", "Alt+V"),
            "dnd_start": self.cfg.get("dnd_start", ""),
            "dnd_end": self.cfg.get("dnd_end", ""),
            "child_mode": bool(self.cfg.get("child_mode", False)),
        }
        try:
            result = self.api.update_profile(**payload)
        except Exception:  # noqa: BLE001
            return False
        self.cfg["city"] = result.get("city", payload["city"])
        self.cfg["city_code"] = result.get("city_code", payload["city_code"])
        self.cfg["profile_dirty"] = False
        return True

    def _announce_profile_sync(self, changed: dict) -> None:
        if "city" in changed or "city_code" in changed:
            city = self.cfg.get("city", "")
            code = self.cfg.get("city_code", "")
            self.status_city.configure(text=city)
            self.append("meta", f"已同步服务端城市：{city}（{code}）\n")
            self._set_status("城市已与服务端同步", "#16a34a")
        elif changed:
            self._set_status("偏好已与服务端同步", "#16a34a")

    def on_account_switched(self, account: dict) -> None:
        self.rebuild_api()
        self.sync_profile()
        self.apply_local_prefs()
        self.account_label.configure(text=self._account_text())
        self.history.clear()
        self.conversation_id = ""
        self.status_online.configure(text="● 在线 · 已连接", fg="#16a34a")
        self.append("meta", f"\n已切换到账号：{account.get('username', '')}\n")
        self.refresh_devices()
        self.check_health()

    def logout(self) -> None:
        try:
            self.api.logout()
        except Exception:  # noqa: BLE001
            pass
        self.cfg["token"] = ""
        self.cfg["refresh_token"] = ""
        self.cfg["user"] = None
        self.save()
        self.account_label.configure(text=self._account_text())
        self.status_online.configure(text="● 离线", fg="#dc2626")
        self.append("meta", "已退出登录。\n")
        dialogs.open_login(self)

    # ------------------------------------------------------------------
    # 偏好
    # ------------------------------------------------------------------
    def apply_profile(self, fields: dict) -> dict:
        """保存资料：先落本机（离线可用），再上传服务端；失败标记待同步。"""
        for key in ("city", "city_code", "common_places", "language", "voice",
                    "wake_word", "hotkey", "dnd_start", "dnd_end", "topmost", "child_mode"):
            if key in fields:
                self.cfg[key] = fields[key]
        self.cfg["profile_dirty"] = True
        self.save()
        try:
            result = self.api.update_profile(**fields)
        except ApiError:
            self.apply_local_prefs()
            raise
        self.cfg.update({
            "city": result.get("city", self.cfg.get("city")),
            "city_code": result.get("city_code", self.cfg.get("city_code", "")),
            "common_places": result.get("common_places", []),
            "language": result.get("language", self.cfg.get("language")),
            "voice": result.get("voice", self.cfg.get("voice")),
            "topmost": result.get("topmost", self.cfg.get("topmost")),
            "child_mode": result.get("child_mode", self.cfg.get("child_mode")),
            "wake_word": result.get("wake_word", self.cfg.get("wake_word")),
            "hotkey": result.get("hotkey", self.cfg.get("hotkey")),
            "dnd_start": result.get("dnd_start", ""),
            "dnd_end": result.get("dnd_end", ""),
        })
        self.cfg["profile_dirty"] = False
        self.save()
        self.apply_local_prefs()
        return result

    def apply_local_prefs(self, initial: bool = False) -> None:
        self.root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self.pin_btn.configure(bg="#eff6ff" if self.cfg.get("topmost") else "#f8fafc",
                               fg=ACCENT if self.cfg.get("topmost") else MUTED)
        self.status_city.configure(text=self.cfg.get("city", "北京"))
        if store.in_dnd(self.cfg):
            self.status_dnd.configure(text="免打扰")
        else:
            self.status_dnd.configure(text="")
        if not initial:
            self._bind_hotkeys()
            self._sync_media_dir()
        if self.cfg.get("wake_enabled") and hasattr(self, "_selected_device"):
            self._start_wake_loop()
        self.account_label.configure(text=self._account_text())

    def toggle_topmost(self) -> None:
        self.cfg["topmost"] = not bool(self.cfg.get("topmost", True))
        self.apply_local_prefs()
        self.save()

    def _sync_media_dir(self) -> None:
        directory = self.cfg.get("music_dir", "")
        if directory and Path(directory).exists():
            files = self.media.load_directory(directory)
            self.media_label.configure(
                text=f"音乐库：{len(files)} 首" if files else "音乐目录为空（支持 wav/mp3）")
        else:
            self.media_label.configure(text="未选择音乐目录（可在设置中指定）")

    # ------------------------------------------------------------------
    # 语音输入
    # ------------------------------------------------------------------
    def toggle_listening(self) -> None:
        if self.listening:
            epoch = self._listen_epoch
            self._set_status("正在结束录音…")
            self.recorder.stop()
            # 看门狗：1.5 秒内回调未回来则强制恢复界面，绝不永久卡住
            self.root.after(1500, lambda: self._check_stop_watchdog(epoch))
            return
        if self.speaking:
            self.stop_speaking()
        if not self.recorder.available:
            messagebox.showwarning(
                "无法录音",
                "当前环境未安装 sounddevice，无法使用麦克风。\n"
                "仍可直接输入文字发送指令。")
            return
        if not self._wait_mic_free():
            self._set_status("麦克风正被唤醒检测占用，请稍后再试", "#d97706")
            return
        self._listen_epoch += 1
        self.listening = True
        self.mic_btn.configure(text="■", bg="#dc2626", fg="white")
        self._set_status("正在准备麦克风…", "#d97706")
        started = self.recorder.start(self._on_record_done, max_seconds=15,
                                      silence_ms=800, auto_stop=True,
                                      device=self.cfg.get("input_device"),
                                      open_timeout=1.5)
        if not started:
            self.listening = False
            self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")

    def _check_stop_watchdog(self, epoch: int) -> None:
        """停止后回调未回来则强制复位界面，并记录一次诊断状态。"""
        if epoch != self._listen_epoch or not self.listening:
            return
        self.recorder.cancel()
        self.listening = False
        self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")
        self._set_status("录音已终止（设备无响应），请再试一次或换用其他麦克风", "#d97706")

    def _on_level(self, level: float) -> None:
        bar = "▁▂▃▄▅▆▇"[:1 + int(level * 6)]
        self.post(lambda: self._set_status(f"正在聆听 {bar * 6}", "#dc2626"))

    def _on_record_done(self, wav: bytes | None, error: str) -> None:
        def finish() -> None:
            self.listening = False
            self._listen_epoch += 1
            self.mic_btn.configure(text="🎤", bg="#f8fafc", fg="#000000")
            if not wav:
                self._set_status(error or "没有录到声音", "#d97706")
                self._resume_wake()
                return
            self._wake_paused = True
            self._wake_pause_until = time.time() + 60
            self._set_status("正在识别…")
            threading.Thread(target=self._recognize_worker, args=(wav,), daemon=True).start()
        self.post(finish)

    def _recognize_worker(self, wav: bytes) -> None:
        speaker = self._identify_speaker(wav)
        try:
            result = self.api.recognize(wav)
            text = (result.get("text") or "").strip()
        except ApiError as exc:
            self.post(self._resume_wake)
            self.post(lambda: self._set_status(f"识别失败：{exc}", "#d97706"))
            self.post(lambda: messagebox.showwarning(
                "语音识别不可用",
                f"{exc}\n\n服务端配置 DXA_ASR_API_BASE / DXA_ASR_API_KEY 后即可使用语音输入；"
                "当前可直接输入文字。"))
            return
        if not text:
            self.post(self._resume_wake)
            self.post(lambda: self._set_status("没有识别到内容", "#d97706"))
            return
        self.post(lambda: self._ask(text, speaker))

    def _identify_speaker(self, wav: bytes) -> str:
        profiles = self.cfg.get("voiceprints") or []
        if not profiles:
            return ""
        vector = audio.voiceprint_vector(wav)
        best_name, best_score = "", 0.0
        for profile in profiles:
            score = audio.cosine(vector, profile.get("vector") or [])
            if score > best_score:
                best_name, best_score = profile.get("name", ""), score
        return best_name if best_score >= 0.985 else ""

    def send_text(self) -> None:
        text = self.entry.get().strip()
        if not text:
            self.mic_btn.focus_set()
            return
        self.entry.delete(0, END)
        self._ask(text)

    # ------------------------------------------------------------------
    # 问答
    # ------------------------------------------------------------------
    def _ask(self, text: str, speaker: str = "") -> None:
        self.suggest_row.pack_forget()
        prefix = f"我{f'（{speaker}）' if speaker else ''}：{text}\n"
        self.append("user", prefix)
        self._set_status("正在思考…")
        self._wake_paused = True
        self._wake_pause_until = time.time() + 60
        threading.Thread(target=self._ask_worker, args=(text, speaker), daemon=True).start()

    def _ask_worker(self, text: str, speaker: str) -> None:
        try:
            result = self.api.ask(text, conversation_id=self.conversation_id,
                                  history=self.history[-6:], speaker=speaker)
        except ApiError as exc:
            self.post(lambda: self._on_ask_error(text, exc))
            return
        self.post(lambda: self._on_answer(result, text))

    def _on_answer(self, result: dict, text: str) -> None:
        answer = result.get("text", "")
        self.last_answer = answer
        self.last_log_id = result.get("log_id", "")
        self.conversation_id = result.get("conversation_id") or self.conversation_id
        self.cfg["conversation_id"] = self.conversation_id
        intent = result.get("intent", "qa")
        tag = INTENT_LABEL.get(intent, intent)
        latency = result.get("latency_ms", 0)
        speaker = result.get("speaker") or ""
        self.append("ai", f"DXA：{answer}\n")
        extra = f"  [{tag} · {latency}ms]"
        children = result.get("suggestions") or []
        if children:
            extra += "  可继续问：" + " / ".join(children[:2])
        self.append("intent", extra + "\n")
        if speaker:
            self.append("speaker", f"  声纹识别：{speaker}\n")

        self.history.extend([
            {"role": "user", "content": text},
            {"role": "assistant", "content": answer},
        ])
        self.history = self.history[-20:]
        self._set_status("就绪")

        for action in result.get("actions") or []:
            self._apply_action(action)
        media_action = result.get("media_action")
        if media_action:
            self._run_media_action(media_action)
        if result.get("reminder"):
            self.refresh_reminders()
        if result.get("memo"):
            self.refresh_reminders()

        if result.get("suggestions"):
            self._render_suggestions(result["suggestions"])
        if self.cfg.get("child_mode") and result.get("result", {}).get("blocked"):
            self._set_status("儿童模式已拦截不适宜内容", "#d97706")

        if self.cfg.get("tts_enabled", True):
            self.speak(answer)
        self._resume_wake()

    def _on_ask_error(self, text: str, exc: ApiError) -> None:
        answer = self._offline_answer(text, exc)
        self.append("ai", f"DXA（离线降级）：{answer}\n")
        self._resume_wake()
        self._set_status("服务端不可用，已本地降级", "#d97706")
        settings = messagebox.askyesno(
            "服务端不可用",
            f"{exc}\n\n是否打开设置修改服务端地址？（离线期间仍支持时间查询与缓存设备控制）")
        if settings:
            dialogs.open_settings(self)

    def _offline_answer(self, text: str, exc: ApiError) -> str:
        if any(key in text for key in ("时间", "几点", "日期", "星期")):
            return datetime.now().strftime("%Y-%m-%d %H:%M") + "（本地时间）"
        if any(key in text for key in ("打开", "关闭", "调到", "空调", "灯")):
            device_id = "ac-living" if "空调" in text else "light-living"
            device = self.local_devices.setdefault(
                device_id, {"name": device_id, "room": "", "on": False, "state": {}})
            device["on"] = "关闭" not in text
            self.refresh_device_tree_offline()
            return f"已执行本地缓存设备指令（离线）：{device.get('name', device_id)}"
        return f"服务端不可用：{exc}。离线仅支持时间查询与已缓存设备控制。"

    def _apply_action(self, action: dict) -> None:
        device_id = action.get("device_id")
        if not device_id:
            return
        act = action.get("action", "on")
        value = action.get("value")
        try:
            self.api.control(device_id, act, value)
            self.api.report(device_id, act, "success", f"客户端执行 {act}")
        except ApiError:
            pass
        device = self.local_devices.setdefault(device_id, {"name": device_id, "state": {}})
        device["on"] = act in ("on", "open", "打开", "set", "调")
        if isinstance(value, int):
            if "temperature" in (device.get("state") or {}):
                device["state"]["temperature"] = value
        self.refresh_device_tree_offline()

    def _render_suggestions(self, items: list[str]) -> None:
        for widget in self.suggest_row.winfo_children():
            widget.destroy()
        for item in items[:4]:
            Button(self.suggest_row, text=item, relief="flat", bg="#f3f4f6", fg="#374151",
                   font=("Microsoft YaHei", 8), cursor="hand2", padx=8,
                   command=lambda value=item: self._ask(value)).pack(side=LEFT, padx=(0, 6))
        if not self.suggest_row.winfo_ismapped():
            self.suggest_row.pack(side="top", fill=X, padx=16, pady=(2, 0), before=self.media_bar)

    def feedback(self, helpful: bool) -> None:
        if not self.last_log_id:
            messagebox.showinfo("提示", "还没有可反馈的回答")
            return
        try:
            self.api.feedback(self.last_log_id, helpful)
        except ApiError as exc:
            messagebox.showerror("反馈失败", str(exc))
            return
        self._set_status("感谢反馈，已记录", "#16a34a")

    # ------------------------------------------------------------------
    # 语音播报
    # ------------------------------------------------------------------
    def speak(self, text: str) -> None:
        if store.in_dnd(self.cfg):
            self._set_status("免打扰时段，已跳过语音播报", "#d97706")
            self._speak_done.set()
            return
        if self.tts_ready is False:
            self._set_status("服务端未配置 TTS，本轮仅显示文字", "#d97706")
            self._speak_done.set()
            return
        if not hasattr(self, "_tts_player"):
            self._tts_player = audio.AudioPlayer()
        self._speak_done.clear()
        self.speaking = True
        self.stop_btn.configure(bg="#fee2e2", fg="#b91c1c")

        def wait_segment(data: bytes, media_type: str) -> None:
            player = self._tts_player
            if not player.play(data, media_type, self.cfg.get("volume", 70)):
                return
            limit = audio.wav_duration(data) if data[:4] == b"RIFF" else 0
            started = time.time()
            while self.speaking:
                length = player.length()
                position = player.position()
                if length > 0 and position >= max(0, length - 120):
                    return
                if limit and time.time() - started > limit + 0.6:
                    return
                if not limit and time.time() - started > 30:
                    return
                time.sleep(0.08)

        def worker() -> None:
            try:
                try:
                    info = self.api.get("/api/v1/voice/stream", {"text": text[:1000]}, timeout=15)
                    segments = info.get("segments") or []
                except ApiError:
                    segments = []
                if not segments:
                    segments = [{"url": "/api/v1/voice/synthesize?text=" +
                                        urllib.parse.quote(text[:300])}]
                for segment in segments[:6]:
                    if not self.speaking:
                        break
                    data = self.api.download(segment["url"], timeout=30)
                    if not data:
                        continue
                    media_type = "audio/wav" if data[:4] == b"RIFF" else "audio/mpeg"
                    wait_segment(data, media_type)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.post(self._tts_finished)

        threading.Thread(target=worker, daemon=True).start()

    def stop_speaking(self) -> None:
        self.speaking = False
        if hasattr(self, "_tts_player"):
            self._tts_player.stop()
        self._tts_finished()

    def _tts_finished(self) -> None:
        self.speaking = False
        self.stop_btn.configure(bg="#f3f4f6", fg="#374151")
        self._speak_done.set()

    def replay_last(self) -> None:
        if not self.last_answer:
            self._set_status("还没有可重播的回答", "#d97706")
            return
        self.stop_speaking()
        self.speak(self.last_answer)

    # ------------------------------------------------------------------
    # 设备
    # ------------------------------------------------------------------
    def refresh_devices(self) -> None:
        if not self.cfg.get("token"):
            self.refresh_device_tree_offline()
            return

        def worker() -> None:
            try:
                items = self.api.devices()
            except ApiError:
                self.post(self.refresh_device_tree_offline)
                return
            store.cache_devices(self.cfg, items)
            store.save_config(self.cfg)
            self.local_devices = {d["id"]: d for d in items}
            self.post(lambda: self._fill_device_tree(items))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_device_tree_offline(self) -> None:
        items = []
        for device_id, device in self.local_devices.items():
            state = device.get("state") or {}
            items.append({
                "id": device_id, "name": device.get("name", device_id),
                "room": device.get("room", ""), "type": device.get("type", ""),
                "on": device.get("on", False), "state": state,
                "online": device.get("online", True),
                "capabilities": device.get("capabilities", ["on_off"]),
                "status_text": "离线" if device.get("online") is False else "",
            })
        self._fill_device_tree(items)
        self.tab_dev.configure(text=f"设备 {len(items)}")

    def _fill_device_tree(self, items: list[dict]) -> None:
        for row in self.dev_tree.get_children():
            self.dev_tree.delete(row)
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
            self.dev_tree.insert("", END, iid=item["id"], values=(
                item.get("name", item["id"]), item.get("room", ""),
                DEV_TYPE_LABELS.get(item.get("type", ""), item.get("type", "")),
                "开启" if state.get("on") else "关闭",
                " · ".join(detail)))
        self.tab_dev.configure(text=f"设备 {len(items)}")
        if self._selected_device and self.dev_tree.exists(self._selected_device):
            self.dev_tree.selection_set(self._selected_device)
            self.on_device_select()

    def on_device_select(self, _event=None) -> None:
        selection = self.dev_tree.selection()
        if not selection:
            return
        device_id = selection[0]
        self._selected_device = device_id
        device = self.local_devices.get(device_id, {})
        state = device.get("state") or {}
        caps = device.get("capabilities") or ["on_off"]
        self.dev_name.configure(text=f"{device.get('name', device_id)}（{device.get('room', '')}）")
        self.bright_row.pack_forget()
        self.temp_row.pack_forget()
        self.mode_row.pack_forget()
        if "brightness" in caps:
            self.bright_scale.set(int(state.get("brightness", 50)))
            self.bright_row.pack(side=LEFT)
        if "temperature" in caps:
            self.temp_label.configure(text=str(state.get("temperature", "--")))
            self.temp_row.pack(side=LEFT)
        if "mode" in caps:
            self.mode_box.configure(values=device.get("modes") or [])
            self.mode_box.set(state.get("mode", ""))
            self.mode_row.pack(side=LEFT)

    def toggle_selected(self) -> None:
        if not self._selected_device:
            messagebox.showinfo("提示", "请先选择设备")
            return
        device = self.local_devices.get(self._selected_device, {})
        action = "off" if (device.get("state") or {}).get("on") else "on"
        self._send_control(self._selected_device, action)

    def toggle_device(self, _event=None) -> None:
        selection = self.dev_tree.selection()
        if not selection:
            return
        device = self.local_devices.get(selection[0], {})
        action = "off" if (device.get("state") or {}).get("on") else "on"
        self._send_control(selection[0], action)

    def set_brightness(self, value) -> None:
        if not self._selected_device:
            return
        target = int(float(value))
        if getattr(self, "_bright_job", None):
            try:
                self.root.after_cancel(self._bright_job)
            except Exception:  # noqa: BLE001
                pass
        self._bright_job = self.root.after(
            350, lambda: self._send_control(self._selected_device, "set", target))

    def step_temperature(self, delta: int) -> None:
        if not self._selected_device:
            return
        current = self.local_devices.get(self._selected_device, {}).get("state", {}).get("temperature", 26)
        try:
            current = int(current)
        except (TypeError, ValueError):
            current = 26
        target = max(16, min(32, current + delta))
        self._send_control(self._selected_device, "set", target)

    def on_mode_change(self, _event=None) -> None:
        if not self._selected_device:
            return
        mode = self.mode_box.get()
        if mode:
            self._send_control(self._selected_device, "set", mode)

    def _send_control(self, device_id: str, action: str, value=None) -> None:
        if not self.cfg.get("token"):
            device = self.local_devices.setdefault(device_id, {"name": device_id, "state": {}})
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
            self.refresh_device_tree_offline()
            self._set_status("离线：已执行本地缓存设备指令", "#d97706")
            return

        def worker() -> None:
            try:
                self.api.control(device_id, action, value)
                self.api.report(device_id, action, "success", "客户端局域网执行")
            except ApiError as exc:
                self.post(lambda: messagebox.showerror("控制失败", str(exc)))
                return
            self.post(self.refresh_devices)
            self.post(lambda: self._set_status("设备已响应", "#16a34a"))

        threading.Thread(target=worker, daemon=True).start()

    def open_web_console(self) -> None:
        """在浏览器打开服务端 Web 控制台，便于在电脑上改配置。"""
        base = str(self.cfg.get("server") or store.DEFAULT_SERVER).rstrip("/")
        try:
            webbrowser.open(base + "/")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", f"无法打开浏览器：{exc}")

    def open_authorize(self) -> None:
        if not self.cfg.get("token"):
            messagebox.showinfo("提示", "请先登录")
            return
        win = Toplevel(self.root)
        win.title("设备授权")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.geometry("420x300+%d+%d" % (self.root.winfo_rootx() + 120, self.root.winfo_rooty() + 100))
        Label(win, text="小米账号扫码授权", bg=CARD, fg="#111827",
              font=("Microsoft YaHei", 12, "bold")).pack(anchor="w", padx=20, pady=(18, 4))
        info = Label(win, text="正在获取授权码…", bg=CARD, fg=MUTED,
                     font=("Microsoft YaHei", 9), wraplength=370, justify="left")
        info.pack(anchor="w", padx=20)
        code_var = StringVar(value="")
        Label(win, textvariable=code_var, bg=CARD, fg=ACCENT,
              font=("Consolas", 20, "bold")).pack(pady=14)
        status = Label(win, text="", bg=CARD, fg=MUTED, font=("Microsoft YaHei", 9))
        status.pack()

        def authorize() -> None:
            code = code_var.get().strip()
            if not code:
                return
            try:
                result = self.api.device_auth(code)
            except ApiError as exc:
                status.configure(text=f"授权失败：{exc}", fg="#dc2626")
                return
            status.configure(text=f"授权成功，已绑定 {len(result.get('devices', []))} 个设备", fg="#16a34a")
            self.refresh_devices()

        def fetch() -> None:
            try:
                session = self.api.device_qr()
            except ApiError as exc:
                info.configure(text=f"获取授权码失败：{exc}")
                return
            code_var.set(session.get("code", ""))
            info.configure(text=session.get("instruction", ""))

        Button(win, text="完成授权", bg=ACCENT, fg="white", relief="flat", cursor="hand2",
               font=("Microsoft YaHei", 9, "bold"), command=authorize).pack(pady=(4, 8), ipadx=10)
        fetch()

    # ------------------------------------------------------------------
    # 提醒
    # ------------------------------------------------------------------
    def refresh_reminders(self) -> None:
        if not self.cfg.get("token"):
            return

        def worker() -> None:
            try:
                rows = self.api.reminders()
                memos = self.api.memos()
            except ApiError:
                return
            self.post(lambda: self._fill_reminders(rows, memos))

        threading.Thread(target=worker, daemon=True).start()

    def _fill_reminders(self, rows: list[dict], memos: list[dict]) -> None:
        for item in self.rem_tree.get_children():
            self.rem_tree.delete(item)
        for row in rows:
            self.rem_tree.insert("", END, iid=row["id"], values=(
                {"countdown": "倒计时", "reminder": "提醒", "alarm": "闹钟"}.get(row["kind"], "提醒"),
                row["text"], row["due_at"][:16].replace("T", " "), row["status"]))
        self.rem_stats.configure(
            text=f"待触发提醒 {len([r for r in rows if r['status'] == 'pending'])} 条 · "
                 f"未完成备忘 {len(memos)} 条")

    def add_reminder(self) -> None:
        text = self.rem_entry.get().strip()
        if not text:
            return
        try:
            self.api.create_reminder(text)
        except ApiError as exc:
            messagebox.showerror("添加失败", str(exc))
            return
        self.rem_entry.delete(0, END)
        self.refresh_reminders()
        self._set_status("提醒已创建", "#16a34a")

    def remove_reminder(self) -> None:
        selection = self.rem_tree.selection()
        if not selection:
            return
        try:
            self.api.delete_reminder(selection[0])
        except ApiError as exc:
            messagebox.showerror("删除失败", str(exc))
            return
        self.refresh_reminders()

    def _poll_reminders(self) -> None:
        def worker() -> None:
            if not self.cfg.get("token"):
                return
            try:
                due = self.api.due_reminders()
            except ApiError:
                return
            for item in due:
                if item["id"] in self._reminder_seen:
                    continue
                self._reminder_seen.add(item["id"])
                self.post(lambda value=item: self._show_reminder(value))

        if self.cfg.get("token"):
            threading.Thread(target=worker, daemon=True).start()
        self.root.after(20_000, self._poll_reminders)

    def _show_reminder(self, item: dict) -> None:
        self.refresh_reminders()
        if winsound is not None:
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:  # noqa: BLE001
                pass
        win = Toplevel(self.root)
        win.title("DXA 提醒")
        win.configure(bg=CARD)
        win.attributes("-topmost", True)
        win.geometry("360x180")
        Label(win, text="⏰ 时间到了", bg=CARD, fg=ACCENT,
              font=("Microsoft YaHei", 12, "bold")).pack(pady=(18, 6))
        Label(win, text=item.get("text", ""), bg=CARD, fg="#111827",
              font=("Microsoft YaHei", 11), wraplength=320).pack(pady=6)

        def snooze() -> None:
            try:
                self.api.snooze(item["id"], 5)
            except ApiError:
                pass
            self._reminder_seen.discard(item["id"])
            win.destroy()

        row = Frame(win, bg=CARD)
        row.pack(pady=10)
        Button(row, text="知道了", bg=ACCENT, fg="white", relief="flat", cursor="hand2",
               command=win.destroy).pack(side=LEFT, padx=6, ipadx=8)
        Button(row, text="5 分钟后提醒", relief="flat", bg="#f3f4f6", cursor="hand2",
               command=snooze).pack(side=LEFT, padx=6, ipadx=6)
        if self.cfg.get("tts_enabled", True):
            self.speak(f"提醒你：{item.get('text', '')}")

    # ------------------------------------------------------------------
    # 媒体
    # ------------------------------------------------------------------
    def _on_media_change(self, state: dict) -> None:
        def update() -> None:
            self.media_play_btn.configure(text="⏸" if state.get("playing") else "▶")
            track = state.get("track") or "未播放"
            total = len(state.get("playlist") or [])
            self.media_label.configure(text=f"{track}" + (f"（{total} 首）" if total else ""))
        self.post(update)

    def _run_media_action(self, action: dict) -> None:
        if action.get("action") == "play" and not self.media.playlist:
            if not self.cfg.get("music_dir"):
                self._set_status("未配置音乐目录，请在设置中指定", "#d97706")
                return
            self.media.load_directory(self.cfg["music_dir"])
        act = action.get("action")
        if act == "play":
            self.media.play()
        elif act == "pause":
            self.media.pause()
        elif act == "next":
            self.media.next()
        elif act == "prev":
            self.media.prev()
        elif act == "volume":
            value = action.get("value", 60)
            self.volume_scale.set(value)
            self.media.set_volume(int(value))

    def media_toggle(self) -> None:
        if not self.media.playlist and self.cfg.get("music_dir"):
            self.media.load_directory(self.cfg["music_dir"])
        if not self.media.playlist:
            messagebox.showinfo("提示", "请先在设置中指定音乐目录（支持 wav/mp3）")
            return
        self.media.toggle()

    def media_next(self) -> None:
        self.media.next()

    def media_prev(self) -> None:
        self.media.prev()

    def media_volume(self, value) -> None:
        self.media.set_volume(int(float(value)))

    # ------------------------------------------------------------------
    # 在线状态
    # ------------------------------------------------------------------
    def check_health(self) -> None:
        def worker() -> None:
            try:
                info = self.api.health()
            except ApiError:
                self.post(lambda: self.status_online.configure(
                    text="● 离线 · 本地降级", fg="#d97706"))
                return
            version = info.get("version", "")
            self.post(lambda: self.status_online.configure(
                text=f"● 在线 · v{version}", fg="#16a34a"))
            try:
                caps = self.api.capabilities()
                self.caps = caps
                self.tts_ready = bool(caps.get("tts"))
            except ApiError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _poll_health(self) -> None:
        if self.cfg.get("token"):
            self.check_health()
            # 每分钟与服务端对齐一次资料：网页端改城市后无需重启客户端即可生效
            if time.time() - self._profile_synced_at > 50:
                self._sync_profile_background(notify=True)
        self.root.after(60_000, self._poll_health)

    # ------------------------------------------------------------------
    # 唤醒词与快捷键
    # ------------------------------------------------------------------
    def _bind_hotkeys(self) -> None:
        """按设置中的组合键注册全局快捷键，并在窗口内绑定同一组合作为兜底。"""
        spec = hotkeys.normalize(self.cfg.get("hotkey") or "Alt+V") or "Alt+V"
        self.cfg["hotkey"] = spec
        if self._tk_hotkey_seq:
            try:
                self.root.unbind(self._tk_hotkey_seq)
            except Exception:  # noqa: BLE001
                pass
            self._tk_hotkey_seq = ""
        seq = hotkeys.to_tk(spec)
        if seq:
            try:
                self.root.bind(seq, lambda _event: self.toggle_listening())
                self._tk_hotkey_seq = seq
            except Exception:  # noqa: BLE001
                self._tk_hotkey_seq = ""
        if self._hotkey_handle is not None and keyboard is not None:
            try:
                keyboard.remove_hotkey(self._hotkey_handle)
            except Exception:  # noqa: BLE001
                pass
            self._hotkey_handle = None
        if keyboard is None:
            # 没有 keyboard 库时仍可在窗口内使用，不视为失败
            self.hotkey_ok = True
            return
        try:
            self._hotkey_handle = keyboard.add_hotkey(
                hotkeys.to_keyboard(spec), lambda: self.post(self.toggle_listening))
            self.hotkey_ok = True
        except Exception:  # noqa: BLE001 - 组合键被占用或无权限
            self._hotkey_handle = None
            self.hotkey_ok = False

    WAKE_ACKS = ("我在", "诶", "在呢")

    def _start_wake_loop(self) -> None:
        if self._wake_running or not self.cfg.get("wake_enabled"):
            return
        self._wake_running = True

        def worker() -> None:
            while self._wake_running:
                if not self.cfg.get("wake_enabled") or not self.cfg.get("token"):
                    time.sleep(1.5)
                    continue
                # 正在聆听、播报或麦克风被占用时不做唤醒检测，避免把自己的回声当成唤醒词
                if self.listening or self.speaking or self.wake_recorder.active:
                    time.sleep(0.4)
                    continue
                if self._wake_paused:
                    if time.time() < self._wake_pause_until:
                        time.sleep(0.4)
                        continue
                    self._wake_paused = False
                word = self.cfg.get("wake_word", "小爱同学")
                chunk = self._capture_chunk(3.0)
                if not chunk:
                    continue
                try:
                    result = self.api.wake_check(word, chunk)
                except ApiError:
                    time.sleep(5)
                    continue
                if result.get("matched"):
                    heard = result.get("text", word)
                    command = result.get("command", "")
                    self.post(lambda h=heard, c=command: self._on_wake_hit(h, c))
                time.sleep(0.4)

        self._wake_thread = threading.Thread(target=worker, daemon=True)
        self._wake_thread.start()

    def _capture_chunk(self, seconds: float) -> bytes | None:
        if not self.wake_recorder.available or self.listening or self.wake_recorder.active:
            return None
        epoch = self._mic_epoch
        holder: dict[str, bytes | None] = {"data": None}
        done = threading.Event()

        def callback(wav, _error) -> None:
            holder["data"] = wav
            done.set()

        started = self.wake_recorder.start(callback, max_seconds=seconds, silence_ms=10_000,
                                           min_seconds=0.1, auto_stop=False,
                                           device=self.cfg.get("input_device"),
                                           open_timeout=1.0)
        if not started:
            return None
        done.wait(seconds + 2)
        self.wake_recorder.cancel()
        if epoch != self._mic_epoch:
            return None
        return holder["data"]

    def _wait_mic_free(self, timeout: float = 1.5) -> bool:
        """切换为手动聆听时，先让唤醒采样释放麦克风。"""
        if not self.wake_recorder.active:
            return True
        self._mic_epoch += 1
        self.wake_recorder.cancel()
        started = time.time()
        while self.wake_recorder.active and time.time() - started < timeout:
            time.sleep(0.05)
        return not self.wake_recorder.active

    def _on_wake_hit(self, heard: str, command: str = "") -> None:
        if self.listening or self.speaking:
            return
        now = time.time()
        if now - self._wake_hit_at < 1.5:
            return
        self._wake_hit_at = now
        self._wake_paused = True
        self._wake_pause_until = now + 45
        self._set_status(f"已唤醒（{heard}）", "#16a34a")
        if not store.in_dnd(self.cfg):
            try:
                self.root.deiconify()
                self.root.lift()
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=self._wake_conversation, args=(command,), daemon=True).start()

    def _wake_conversation(self, command: str = "") -> None:
        """像音箱一样先答应一声「我在」，再收音等待指令。"""
        ack = random.choice(self.WAKE_ACKS)
        spoken = False
        if self.cfg.get("tts_enabled", True) and not store.in_dnd(self.cfg) \
                and self.tts_ready is not False:
            started = threading.Event()

            def ack_worker() -> None:
                self._speak_done.clear()
                started.set()
                self.speak(ack)

            self.post(ack_worker)
            started.wait(2.0)
            self._speak_done.wait(8.0)
            spoken = True
        if not spoken:
            self.post(self._beep)
            time.sleep(0.25)
        else:
            time.sleep(0.12)
        cmd = (command or "").strip(" ，。,.!?！？、")
        if len(cmd) >= 2:
            self.post(lambda: self._ask(cmd))
        else:
            self.post(self.toggle_listening)

    def _beep(self) -> None:
        if winsound is not None:
            try:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:  # noqa: BLE001
                pass

    def _resume_wake(self) -> None:
        self._wake_paused = False

    # ------------------------------------------------------------------
    # 托盘与退出
    # ------------------------------------------------------------------
    def _tray_image(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((4, 4, 60, 60), radius=16, fill=(37, 99, 235, 255))
        draw.ellipse((25, 15, 39, 38), fill=(255, 255, 255, 255))
        draw.rectangle((30, 36, 34, 45), fill=(255, 255, 255, 255))
        draw.arc((20, 25, 44, 49), 0, 180, fill=(255, 255, 255, 255), width=3)
        draw.line((32, 49, 32, 56), fill=(255, 255, 255, 255), width=3)
        return img

    def _ensure_tray(self) -> None:
        if self.tray_icon is not None or pystray is None or Image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("显示主界面", lambda: self.post(self.show_window), default=True),
            pystray.MenuItem("开始说话", lambda: self.post(self.toggle_listening)),
            pystray.MenuItem("隐藏主界面", lambda: self.post(self.root.withdraw)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 DXA", lambda: self.post(self.quit_app)),
        )
        self.tray_icon = pystray.Icon("dxa", self._tray_image(), "DXA 桌面助手", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def hide_to_tray(self) -> None:
        if pystray is None or Image is None:
            self.root.iconify()
            return
        self._ensure_tray()
        self.root.withdraw()
        self._set_status("已隐藏到系统托盘，右键托盘图标可退出")

    def show_window(self) -> None:
        self.root.deiconify()
        try:
            self.root.state("normal")
        except Exception:  # noqa: BLE001
            pass
        self.root.lift()
        self.root.focus_force()

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._wake_running = False
        try:
            self.recorder.cancel()
            self.wake_recorder.cancel()
        except Exception:  # noqa: BLE001
            pass
        self.media.stop()
        if hasattr(self, "_tts_player"):
            self._tts_player.cleanup()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:  # noqa: BLE001
                pass
        if keyboard is not None:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:  # noqa: BLE001
                pass
        self.save()
        self.root.destroy()


def main() -> None:
    root = Tk()
    try:
        root.tk.call("tk", "scaling", 1.2)
    except Exception:  # noqa: BLE001
        pass
    app = DxaApp(root)
    app._start_wake_loop()
    root.mainloop()


if __name__ == "__main__":
    main()
