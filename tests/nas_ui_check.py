"""用最小 CDP 客户端验证 NAS 控制台登录后渲染（临时账号，用完删除）。"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18000"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
DPORT = 9337
OUT = r"C:\Users\utter\AppData\Local\Temp\dxa-nas-shot"


def http(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{DPORT}{path}", timeout=10) as r:
        return json.loads(r.read())


class WS:
    def __init__(self, url: str):
        host_port, path = url.split("://", 1)[1].split("/", 1)
        host, port = host_port.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.s.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        assert b"101" in buf.split(b"\r\n")[0], buf[:120]

    def send(self, obj):
        data = json.dumps(obj).encode()
        head = bytearray([0x81])
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack("!H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack("!Q", n)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.s.sendall(bytes(head) + masked)

    def _read(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv(self):
        b1, b2 = self._read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
        if b2 & 0x80:
            self._read(4)
        return json.loads(self._read(n).decode())

    def call(self, mid, method, params=None):
        self.send({"id": mid, "method": method, "params": params or {}})
        while True:
            msg = self.recv()
            if msg.get("id") == mid:
                return msg


def api(path, data=None, method="POST", token=None):
    body = json.dumps(data).encode() if data is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"null")


def main():
    os.makedirs(OUT, exist_ok=True)
    user = "uiv_" + str(int(time.time()))[-8:]
    pw = "Uiv#2026abc"
    reg = api("/api/v1/auth/register", {"username": user, "password": pw, "confirm_password": pw})
    tok = reg["access_token"]
    print("临时账号:", user)

    profile = os.path.join(OUT, "profile")
    proc = subprocess.Popen([EDGE, "--headless=new", "--disable-gpu", "--no-sandbox",
                             f"--remote-debugging-port={DPORT}", f"--user-data-dir={profile}",
                             "--window-size=1440,940", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            time.sleep(0.5)
            try:
                ver = http("/json/version")
                break
            except Exception:
                continue
        else:
            raise RuntimeError("Edge 未就绪")

        tabs = http("/json/list")
        page = next(t for t in tabs if t["type"] == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        ws.call(1, "Page.enable")
        ws.call(2, "Runtime.enable")
        ws.call(3, "Page.navigate", {"url": BASE + "/"})
        time.sleep(3)
        js = (f"localStorage.setItem('dxa_token', {json.dumps(tok)});"
              "localStorage.setItem('dxa_refresh','');"
              f"localStorage.setItem('dxa_user', {json.dumps(user)}); location.reload(); 'ok'")
        ws.call(4, "Runtime.evaluate", {"expression": js})
        time.sleep(4.5)

        info = ws.call(5, "Runtime.evaluate", {
            "expression": "JSON.stringify({title:document.title,"
                          "nav:[].map.call(document.querySelectorAll('#nav .nav-item'),"
                          "e=>e.innerText.trim()),"
                          "view:(document.querySelector('.view.active')||{}).id||'',"
                          "cards:document.querySelectorAll('.card').length,"
                          "login:!!document.getElementById('loginCard')})",
            "returnByValue": True})
        data = json.loads(info["result"]["result"]["value"])
        print("页面:", data["title"])
        print("侧边栏:", data["nav"])
        print("当前视图:", data["view"], "| 卡片数:", data["cards"], "| 仍在登录页:", data["login"])

        shot = ws.call(6, "Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
        path = os.path.join(OUT, "nas-logged-in.png")
        with open(path, "wb") as f:
            f.write(base64.b64decode(shot["result"]["data"]))
        print("截图:", path)

        # 切到设备页再截一张
        ws.call(7, "Runtime.evaluate", {"expression": "document.querySelector('#nav .nav-item[data-view=devices]').click()"})
        time.sleep(2.5)
        shot2 = ws.call(8, "Page.captureScreenshot", {"format": "png"})
        path2 = os.path.join(OUT, "nas-devices.png")
        with open(path2, "wb") as f:
            f.write(base64.b64decode(shot2["result"]["data"]))
        print("截图2:", path2)
    finally:
        proc.kill()
        try:
            api("/api/v1/user/account", method="DELETE", token=tok)
            print("临时账号已删除")
        except Exception as exc:  # noqa: BLE001
            print("删除临时账号失败:", exc)


if __name__ == "__main__":
    sys.exit(main())
