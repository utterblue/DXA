"""行政区划接口：省/市/县区树、关键字（含拼音）检索与编码解析。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Response

from .. import regions

router = APIRouter(prefix="/api/v1/regions", tags=["regions"])

_CACHE = "public, max-age=86400"


def _version() -> str:
    return "dxa-regions-1"


@router.get("")
def tree(response: Response):
    """完整三级区划（含经纬度、拼音），前端一次加载后本地筛选。"""
    response.headers["Cache-Control"] = _CACHE
    return {"version": _version(), "provinces": regions.provinces()}


@router.get("/search")
def search(
    response: Response,
    q: str = Query(default="", max_length=40),
    limit: int = Query(default=30, ge=1, le=100),
):
    """快速索引：支持汉字、全拼、首字母与行政区编码。"""
    response.headers["Cache-Control"] = "public, max-age=3600"
    return {"items": regions.search(q, limit)}


@router.get("/resolve")
def resolve(response: Response, code: str = Query(default="", max_length=12)):
    """按编码取名称与坐标；code 无效时返回 404 语义的空结果。"""
    response.headers["Cache-Control"] = _CACHE
    loc = regions.resolve(code)
    if not loc:
        return {"ok": False, "item": None}
    return {"ok": True, "item": loc}


@router.get("/stats")
def stats():
    return regions.stats()
