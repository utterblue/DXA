"""DXA 客户端 API 访问层：HTTP 封装、令牌自动刷新、音频上传下载。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

USER_AGENT = "DXA-Client/1.0"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status


class ApiClient:
    def __init__(self, base: str, token: str = "", refresh_token: str = "",
                 on_credentials: Optional[Any] = None):
        self.base = (base or "").rstrip("/")
        self.token = token or ""
        self.refresh_token = refresh_token or ""
        self.on_credentials = on_credentials

    # ---------- 底层 ----------
    def _headers(self, auth: bool, json_body: bool) -> dict:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if json_body:
            headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def _parse_error(self, exc: urllib.error.HTTPError) -> ApiError:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            detail = json.loads(raw).get("detail", raw)
        except Exception:  # noqa: BLE001
            detail = f"服务端返回 {exc.code}"
        if isinstance(detail, (dict, list)):
            detail = json.dumps(detail, ensure_ascii=False)
        return ApiError(str(detail), exc.code)

    def _send(self, req: urllib.request.Request, timeout: float) -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def request(self, method: str, path: str, data: Optional[dict] = None,
                params: Optional[dict] = None, auth: bool = True,
                timeout: float = 15.0) -> Any:
        if not self.base:
            raise ApiError("尚未配置服务端地址")
        url = self.base + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        attempt = 0
        while True:
            req = urllib.request.Request(url, data=payload, headers=self._headers(auth, data is not None),
                                         method=method)
            try:
                raw = self._send(req, timeout)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and auth and self.refresh_token and attempt == 0:
                    attempt += 1
                    if self.refresh():
                        continue
                raise self._parse_error(exc) from exc
            except urllib.error.URLError as exc:
                raise ApiError(f"无法连接服务端：{exc.reason}") from exc
            except TimeoutError as exc:
                raise ApiError("连接服务端超时") from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    # ---------- 令牌 ----------
    def refresh(self) -> bool:
        if not self.refresh_token:
            return False
        try:
            result = self.request("POST", "/api/v1/auth/refresh",
                                  {"refresh_token": self.refresh_token}, auth=False, timeout=10)
        except ApiError:
            return False
        self.token = result.get("access_token", "")
        self.refresh_token = result.get("refresh_token", self.refresh_token)
        if self.on_credentials:
            self.on_credentials(self.token, self.refresh_token)
        return bool(self.token)

    # ---------- 便捷方法 ----------
    def get(self, path: str, params: Optional[dict] = None, timeout: float = 15.0) -> Any:
        return self.request("GET", path, params=params, timeout=timeout)

    def post(self, path: str, data: Optional[dict] = None, auth: bool = True,
             timeout: float = 15.0) -> Any:
        return self.request("POST", path, data or {}, auth=auth, timeout=timeout)

    def put(self, path: str, data: Optional[dict] = None) -> Any:
        return self.request("PUT", path, data or {})

    def delete(self, path: str, params: Optional[dict] = None) -> Any:
        return self.request("DELETE", path, params=params)

    def health(self) -> dict:
        return self.request("GET", "/healthz", auth=False, timeout=4)

    def capabilities(self) -> dict:
        return self.get("/api/v1/admin/capabilities")

    # ---------- 账号 ----------
    def login(self, username: str, password: str) -> dict:
        return self.post("/api/v1/auth/login", {"username": username, "password": password}, auth=False)

    def register(self, username: str, password: str, confirm: str, phone: str = "") -> dict:
        payload = {"username": username, "password": password, "confirm_password": confirm}
        if phone:
            payload["phone"] = phone
        return self.post("/api/v1/auth/register", payload, auth=False)

    def sms_send(self, phone: str) -> dict:
        return self.post("/api/v1/auth/sms/send", {"phone": phone, "purpose": "login"}, auth=False)

    def sms_login(self, phone: str, code: str) -> dict:
        return self.post("/api/v1/auth/sms/login", {"phone": phone, "code": code}, auth=False)

    def profile(self, timeout: float = 15.0) -> dict:
        return self.get("/api/v1/user/profile", timeout=timeout)

    def update_profile(self, **fields) -> dict:
        return self.put("/api/v1/user/profile", fields)

    def change_password(self, old: str, new: str, confirm: str) -> dict:
        return self.put("/api/v1/auth/password",
                        {"old_password": old, "new_password": new, "confirm_password": confirm})

    def logout(self) -> None:
        if self.refresh_token:
            try:
                self.post("/api/v1/auth/logout", {"refresh_token": self.refresh_token})
            except ApiError:
                pass

    # ---------- 语音 ----------
    def recognize(self, wav_bytes: bytes, filename: str = "audio.wav") -> dict:
        boundary = "----DXAClientBoundary"
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"{filename}\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n".encode(),
            wav_bytes,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        req = urllib.request.Request(
            self.base + "/api/v1/voice/recognize", data=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Authorization": "Bearer " + self.token,
                "User-Agent": USER_AGENT,
            },
        )
        try:
            return json.loads(self._send(req, 40).decode())
        except urllib.error.HTTPError as exc:
            raise self._parse_error(exc) from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"无法连接服务端：{exc.reason}") from exc

    def wake_check(self, word: str, wav_bytes: bytes) -> dict:
        boundary = "----DXAWakeBoundary"
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"wake.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n".encode(),
            wav_bytes,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        url = self.base + "/api/v1/voice/wake-check?" + urllib.parse.urlencode({"word": word})
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": "Bearer " + self.token,
            "User-Agent": USER_AGENT,
        })
        try:
            return json.loads(self._send(req, 30).decode())
        except urllib.error.HTTPError as exc:
            raise self._parse_error(exc) from exc

    def download(self, path: str, timeout: float = 30) -> bytes:
        url = path if path.startswith("http") else self.base + path
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + self.token, "User-Agent": USER_AGENT,
        })
        try:
            return self._send(req, timeout)
        except urllib.error.HTTPError as exc:
            raise self._parse_error(exc) from exc

    # ---------- 问答 ----------
    def ask(self, text: str, conversation_id: str = "", history: Optional[list] = None,
            speaker: str = "", timeout: float = 40) -> dict:
        return self.post("/api/v1/assistant/query", {
            "text": text, "source": "voice", "conversation_id": conversation_id,
            "history": history or [], "speaker": speaker,
        }, timeout=timeout)

    def feedback(self, log_id: str, helpful: bool) -> dict:
        return self.post("/api/v1/assistant/feedback", {"log_id": log_id, "helpful": helpful})

    # ---------- 设备与场景 ----------
    def devices(self) -> list:
        return self.get("/api/v1/device/list")

    def device_status(self, device_id: str) -> dict:
        return self.get("/api/v1/device/status", {"device_id": device_id})

    def control(self, device_id: str, action: str, value: Any = None) -> dict:
        return self.post("/api/v1/device/control",
                         {"device_id": device_id, "action": action, "value": value})

    def device_qr(self) -> dict:
        return self.get("/api/v1/device/qr")

    def device_auth(self, code: str) -> dict:
        return self.post("/api/v1/device/auth", {"code": code})

    def report(self, device_id: str, action: str, status: str = "success",
               detail: str = "", value: Any = None) -> dict:
        return self.post("/api/v1/device/report", {
            "device_id": device_id, "action": action, "status": status,
            "detail": detail, "value": value,
        })

    def scenes(self) -> list:
        return self.get("/api/v1/scenes")

    def create_scene(self, name: str, actions: list) -> dict:
        return self.post("/api/v1/scenes", {"name": name, "actions": actions})

    def delete_scene(self, scene_id: str) -> dict:
        return self.delete(f"/api/v1/scenes/{scene_id}")

    def run_scene(self, scene_id: str) -> dict:
        return self.post(f"/api/v1/scenes/{scene_id}/execute")

    # ---------- 提醒与备忘 ----------
    def reminders(self) -> list:
        return self.get("/api/v1/reminders")

    def create_reminder(self, text: str, due_at: str = "", kind: str = "reminder") -> dict:
        return self.post("/api/v1/reminders", {"text": text, "due_at": due_at, "kind": kind})

    def delete_reminder(self, reminder_id: str) -> dict:
        return self.delete(f"/api/v1/reminders/{reminder_id}")

    def due_reminders(self) -> list:
        return self.get("/api/v1/reminders/due")

    def snooze(self, reminder_id: str, minutes: int = 5) -> dict:
        return self.request("POST", f"/api/v1/reminders/{reminder_id}/snooze",
                            params={"minutes": minutes}, timeout=10)

    def memos(self, done: bool = False) -> list:
        return self.get("/api/v1/memos", {"done": str(done).lower()})

    def create_memo(self, content: str) -> dict:
        return self.post("/api/v1/memos", {"content": content})

    def finish_memo(self, memo_id: str, content: str) -> dict:
        return self.put(f"/api/v1/memos/{memo_id}", {"content": content, "done": True})

    def delete_memo(self, memo_id: str) -> dict:
        return self.delete(f"/api/v1/memos/{memo_id}")

    # ---------- 媒体 ----------
    def media_state(self) -> dict:
        return self.get("/api/v1/media/state")

    def media_command(self, action: str, value: Any = None, track: str = "") -> dict:
        return self.post("/api/v1/media/state", {"action": action, "value": value, "track": track})

    # ---------- 技能与历史 ----------
    def skills(self) -> list:
        return self.get("/api/v1/skills")

    def create_skill(self, question: str, answer: str, enabled: bool = True) -> dict:
        return self.post("/api/v1/skills", {"question": question, "answer": answer, "enabled": enabled})

    def update_skill(self, skill_id: str, question: str, answer: str, enabled: bool) -> dict:
        return self.put(f"/api/v1/skills/{skill_id}",
                        {"question": question, "answer": answer, "enabled": enabled})

    def delete_skill(self, skill_id: str) -> dict:
        return self.delete(f"/api/v1/skills/{skill_id}")

    def history(self, limit: int = 50, keyword: str = "") -> list:
        return self.get("/api/v1/history", {"limit": limit, "keyword": keyword or None})

    def clear_history(self) -> dict:
        return self.delete("/api/v1/history")

    def export_history(self) -> bytes:
        return self.download("/api/v1/history/export")

    def stats(self) -> dict:
        return self.get("/api/v1/user/stats")
