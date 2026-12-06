"""请求体模型（Pydantic v1/v2 兼容写法）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class RegisterRequest(BaseModel):
    username: str
    password: str
    confirm_password: Optional[str] = None
    phone: Optional[str] = None


class LoginRequest(BaseModel):
    username: str
    password: str


class SmsSendRequest(BaseModel):
    phone: str
    purpose: str = "login"


class SmsLoginRequest(BaseModel):
    phone: str
    code: str


class RefreshRequest(BaseModel):
    refresh_token: str


class PasswordUpdate(BaseModel):
    old_password: str
    new_password: str
    confirm_password: Optional[str] = None


class ProfileUpdate(BaseModel):
    city: Optional[str] = None
    city_code: Optional[str] = None
    common_places: Optional[List[str]] = None
    language: Optional[str] = None
    voice: Optional[str] = None
    topmost: Optional[bool] = None
    child_mode: Optional[bool] = None
    wake_word: Optional[str] = None
    hotkey: Optional[str] = None
    dnd_start: Optional[str] = None
    dnd_end: Optional[str] = None
    voiceprints: Optional[List[Dict[str, Any]]] = None


class QueryRequest(BaseModel):
    text: str
    history: Optional[List[Dict[str, str]]] = None
    source: Optional[str] = "text"
    conversation_id: Optional[str] = ""
    speaker: Optional[str] = ""


class FeedbackRequest(BaseModel):
    log_id: str
    helpful: bool = True


class DeviceAuthRequest(BaseModel):
    code: str
    redirect_uri: Optional[str] = None


class DeviceReportRequest(BaseModel):
    device_id: str
    action: str
    value: Optional[Any] = None
    status: str = "success"
    detail: Optional[str] = None


class DeviceControlRequest(BaseModel):
    device_id: str
    action: str
    value: Optional[Any] = None


class SceneRequest(BaseModel):
    name: str
    actions: List[Dict[str, Any]] = []


class ReminderRequest(BaseModel):
    text: str
    due_at: Optional[str] = None
    kind: str = "reminder"
    repeat_rule: Optional[str] = ""


class MemoRequest(BaseModel):
    content: str
    due_at: Optional[str] = ""
    done: Optional[bool] = None


class MediaCommandRequest(BaseModel):
    action: str
    value: Optional[Any] = None
    track: Optional[str] = None


class SkillRequest(BaseModel):
    question: str
    answer: str
    enabled: bool = True
