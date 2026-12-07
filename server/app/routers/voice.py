"""语音识别与语音合成。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

from .. import config, services, settings
from ..deps import current_user, write_log

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])

ALLOWED_SUFFIX = (".wav", ".mp3", ".m4a", ".webm", ".ogg", ".pcm")


@router.get("/capabilities")
def capabilities(user=Depends(current_user)):
    sms = settings.get("sms")
    traffic = settings.get("traffic")
    return {
        "asr": services.asr_configured(),
        "tts": services.tts_configured(),
        "llm": services.llm_configured(),
        "sms": bool((sms.get("provider") and sms.get("api_key")) or sms.get("dev_mode")),
        "traffic": bool(traffic.get("api") and traffic.get("api_key")),
        "asr_engine": services.asr_engine(),
        "tts_engine": services.tts_engine(),
        "wake_local_gate": config.WAKE_WORD_LOCAL,
    }


@router.post("/recognize")
async def recognize(audio: UploadFile = File(...), user=Depends(current_user)):
    raw = await audio.read()
    if not raw:
        raise HTTPException(400, "音频内容为空")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "音频文件过大（上限 20MB）")
    filename = audio.filename or "audio.wav"
    if not filename.lower().endswith(ALLOWED_SUFFIX):
        filename = "audio.wav"
    try:
        text = services.transcribe(raw, filename)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"语音识别暂不可用：{exc}") from exc
    if not text:
        raise HTTPException(422, "没有识别到语音内容，请再说一次")
    return {"text": text, "provider": services.asr_engine()}


@router.get("/synthesize")
def synthesize(text: str = Query(..., max_length=1000), user=Depends(current_user)):
    audio, media_type, source = services.synthesize(text)
    return Response(
        content=audio, media_type=media_type,
        headers={"X-DXA-TTS-Source": source, "Cache-Control": "private, max-age=3600"},
    )


@router.get("/stream")
def stream(text: str = Query(..., max_length=2000), user=Depends(current_user)):
    """分段返回语音地址，客户端可按段播放，首包延迟更低。"""
    from urllib.parse import quote
    segments = services.split_sentences(text)
    return {
        "count": len(segments),
        "segments": [
            {"index": index, "text": item,
             "url": "/api/v1/voice/synthesize?text=" + quote(item[:300])}
            for index, item in enumerate(segments)
        ],
    }


@router.post("/wake-check")
async def wake_check(word: str = Query(...), audio: UploadFile = File(...), user=Depends(current_user)):
    """语音唤醒检测：识别短音频并判断是否包含唤醒词。"""
    raw = await audio.read()
    if len(raw) > 3 * 1024 * 1024:
        raise HTTPException(413, "唤醒检测音频过大")
    try:
        text = services.transcribe(raw, "wake.wav")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"语音识别暂不可用：{exc}") from exc
    matched, command = services.wake_match(word, text or "")
    if matched:
        write_log(user["id"], word, text, "wake", "唤醒成功", 0, "success",
                  {"matched": True, "command": command[:100]})
    return {"matched": matched, "text": text, "word": word, "command": command}
