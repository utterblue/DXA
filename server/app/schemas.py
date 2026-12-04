"""请求体模型（Pydantic v1/v2 兼容写法）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel


class RegisterRequest(BaseModel):
    username: str
    password: str


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class ProfileUpdate(BaseModel):
    city: Optional[str] = None
    common_places: Optional[List[str]] = None
    language: Optional[str] = None
    voice: Optional[str] = None
    topmost: Optional[bool] = None


class QueryRequest(BaseModel):
    text: str
    history: Optional[List[Dict[str, str]]] = None
    source: Optional[str] = "text"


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


class SkillRequest(BaseModel):
    question: str
    answer: str
    enabled: bool = True
