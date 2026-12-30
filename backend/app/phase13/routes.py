"""Phase 13 REST Endpoints: Audio Profile, Streaming Metrics, Interruption & Screen Change Observer."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .audio_stream import get_audio_profile_status, streaming_audio_manager
from .change_observer import screen_change_observer
from .interruption import detect_interruption_intent, global_escape_hook
from .speculative_planner import speculative_planner

router = APIRouter(
    prefix="/api/phase13",
    tags=["Phase 13 Real-Time Voice & Streaming"],
    dependencies=[Depends(require_control_token)],
)


class InterruptCheckRequest(BaseModel):
    text: str
    is_busy: bool = False


class KeyboardHookRequest(BaseModel):
    enabled: bool


@router.get("/status")
async def phase13_status():
    return {
        "streaming": streaming_audio_manager.get_status(),
        "keyboard_hook": global_escape_hook.get_status(),
        "screen_observer": screen_change_observer.get_status(),
        "emergency_stop_active": security_gateway.is_emergency_stopped(),
    }


@router.get("/audio/profile")
async def audio_profile():
    return get_audio_profile_status()


@router.get("/metrics")
async def phase13_metrics():
    return {
        "latency": speculative_planner.metrics.snapshot(),
        "prevented_duplicates": speculative_planner.dedup.prevented_duplicates,
        "early_transcripts": streaming_audio_manager.total_early_transcripts,
        "auto_finalizations": streaming_audio_manager.total_auto_finalizations,
    }


@router.post("/interrupt")
async def trigger_interrupt():
    from ..websocket.manager import manager

    cancelled = manager.cancel_all_active()
    with speculative_planner.metrics._lock:
        speculative_planner.metrics.interruptions_handled += 1
    return {
        "success": True,
        "cancelled_sessions": cancelled,
        "message": "Active voice and streaming operations interrupted, sir.",
    }


@router.post("/interrupt/classify")
async def classify_interrupt(req: InterruptCheckRequest):
    return detect_interruption_intent(req.text, is_busy=req.is_busy)


@router.post("/keyboard-hook")
async def toggle_keyboard_hook(req: KeyboardHookRequest):
    from ..websocket.manager import manager

    if req.enabled:
        def _on_double_esc(reason: str) -> None:
            manager.cancel_all_active(reason=reason)
            with speculative_planner.metrics._lock:
                speculative_planner.metrics.interruptions_handled += 1

        st = global_escape_hook.start(_on_double_esc)
    else:
        st = global_escape_hook.stop()
    return {"success": True, "keyboard_hook": st}


@router.get("/observer/status")
async def observer_status():
    return screen_change_observer.get_status()


@router.post("/observer/authorize")
async def observer_authorize():
    res = screen_change_observer.authorize(source="rest_user_authorized")
    if not res.get("success"):
        raise HTTPException(status_code=403, detail=res.get("error", "Cannot authorize observer"))
    return res


@router.post("/observer/disable")
async def observer_disable():
    return screen_change_observer.disable(reason="rest_user_revoked")
