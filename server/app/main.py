"""DXA 服务端入口：FastAPI 应用装配、落地页与健康检查。"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config
from .db import init_db
from .routers import (
    admin_config as admin_config_router,
    assistant as assistant_router,
    auth as auth_router,
    devices as devices_router,
    history as history_router,
    media as media_router,
    memos as memos_router,
    ops as ops_router,
    regions as regions_router,
    reminders as reminders_router,
    scenes as scenes_router,
    skills as skills_router,
    users as users_router,
    voice as voice_router,
)

START_TIME = time.time()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    from . import settings
    if settings.get("sms").get("dev_mode") or config.SMS_DEV_MODE:
        print(
            "[dxa][安全警告] 短信开发模式已开启：验证码会随接口返回，"
            "任何人都可冒用手机号登录。仅限本机联调，公网部署请立即关闭并接入真实短信网关。",
            flush=True,
        )
    yield


app = FastAPI(
    title="DXA Server",
    version=config.APP_VERSION,
    description="DXA 桌面语音助手服务端：账号、语音、语义路由、设备控制与运维接口",
    lifespan=lifespan,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=config.CORS_ALLOW_CREDENTIALS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

for router in (
    auth_router.router, users_router.router, voice_router.router,
    assistant_router.router, devices_router.router, scenes_router.router,
    reminders_router.router, memos_router.router, media_router.router,
    skills_router.router, history_router.router, ops_router.router,
    regions_router.router, admin_config_router.router,
):
    app.include_router(router)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    """未处理异常统一记录告警，便于运维接口查看。"""
    from .deps import add_alert
    try:
        add_alert("error", f"{request.method} {request.url.path} 处理失败：{type(exc).__name__}", "server")
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse(status_code=500, content={"detail": "服务端内部错误，请稍后重试"})


WEB_DIR = Path(__file__).resolve().parent / "web"

app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """Web 控制台：未登录显示登录页，登录后进入配置与管理界面。"""
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/healthz")
def healthz():
    return {
        "status": "ok", "service": "dxa-server", "version": app.version,
        "uptime_seconds": int(time.time() - START_TIME),
    }
