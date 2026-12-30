"""Phase 17 REST Endpoints — Personal Voice ID, Fast Command Router & Original OpenUltron Orb Assets."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .fast_router import fast_command_router
from .voice_id import decode_audio_bytes, personal_voice_id

router = APIRouter(
    prefix="/api/phase17",
    tags=["Phase 17 Orb, Voice ID & Fast Router"],
    dependencies=[Depends(require_control_token)],
)

MAX_VERIFY_BYTES = 30 * 16000 * 2  # Max 30s of 16kHz 16-bit mono PCM (mirrors OpenUltron 413 guard)
_ASSETS_DIR = (Path(__file__).resolve().parent / "assets" / "widget_orb").resolve()


class ToggleRequest(BaseModel):
    enabled: bool


class ThresholdRequest(BaseModel):
    threshold: float = Field(..., ge=0.15, le=0.80)


class FastClassifyRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=200)


@router.get("/voiceid/status")
async def voiceid_status():
    return personal_voice_id.get_status()


@router.post("/voiceid/toggle")
async def voiceid_toggle(req: ToggleRequest):
    return personal_voice_id.set_enabled(req.enabled)


@router.post("/voiceid/threshold")
async def voiceid_threshold(req: ThresholdRequest):
    return personal_voice_id.set_threshold(req.threshold)


@router.post("/voiceid/enroll")
async def voiceid_enroll(
    clips: List[UploadFile] = File(...),
    mode: str = Query("replace", pattern="^(replace|blend)$"),
    languages: Optional[str] = Query(None),
):
    dec = security_gateway.check_action("voiceid_manage", {"op": f"enroll_{mode}"}, source="rest_phase17")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    if len(clips) < 1:
        raise HTTPException(status_code=400, detail="Provide at least 1 audio clip (3+ recommended).")
    decoded = []
    for f in clips[:10]:
        raw = await f.read()
        if len(raw) > MAX_VERIFY_BYTES:
            raise HTTPException(status_code=413, detail=f"Clip '{f.filename}' exceeds 30s limit.")
        audio, _ = decode_audio_bytes(raw)
        decoded.append(audio)
    lang_list = [x.strip() for x in (languages or "auto").split(",") if x.strip()]
    res = personal_voice_id.enroll(decoded, languages=lang_list, mode=mode)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Enrollment failed."))
    return res


@router.post("/voiceid/retrain")
async def voiceid_retrain(
    clips: List[UploadFile] = File(...),
    languages: Optional[str] = Query(None),
):
    return await voiceid_enroll(clips=clips, mode="blend", languages=languages)


@router.delete("/voiceid/profile")
async def voiceid_forget():
    dec = security_gateway.check_action("voiceid_manage", {"op": "forget"}, source="rest_phase17")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return personal_voice_id.forget()


@router.post("/voiceid/verify")
async def voiceid_verify(
    request: Request,
    rate: int = Query(16000, ge=8000, le=96000),
    pending_approval: bool = Query(False),
):
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > MAX_VERIFY_BYTES:
            raise HTTPException(status_code=413, detail="Audio exceeds 30-second verification limit.")
    audio, _ = decode_audio_bytes(bytes(buf), fallback_rate=rate)
    return personal_voice_id.verify(audio, pending_approval=pending_approval)


@router.get("/fast-router/stats")
async def fast_stats():
    return fast_command_router.get_stats()


@router.post("/fast-router/classify")
async def fast_classify(req: FastClassifyRequest):
    intent, conf, params = fast_command_router.classify(req.text)
    safe_params = {k: v for k, v in params.items() if k != "record"}
    return {
        "text": req.text,
        "intent": intent,
        "confidence": conf,
        "params": safe_params,
        "would_use_fast_path": bool(intent and conf >= 0.85),
    }


@router.get("/orb/assets")
async def orb_assets():
    red = sorted(p.name for p in (_ASSETS_DIR / "red").glob("*.webp")) if (_ASSETS_DIR / "red").exists() else []
    blue = sorted(p.name for p in (_ASSETS_DIR / "blue").glob("*.webp")) if (_ASSETS_DIR / "blue").exists() else []
    return {
        "source_repo": "https://github.com/codeWithNitish01/OpenUltron",
        "license": "Apache-2.0",
        "renderer": "neuralOrb.ts WebGL2 shader -> animated WebP loops (OpenUltron widget_orb architecture)",
        "red_assets": red,
        "blue_assets": blue,
        "zero_mic_listener": True,
    }
