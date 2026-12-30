"""Phase 21 REST Routes — Adaptive Performance, Audio Device Selection & Safe Diagnostics."""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .audio_devices import audio_device_manager, build_test_chime_wav
from .perf_manager import perf_manager

router = APIRouter(
    prefix="/api/phase21",
    tags=["Phase 21 Optimization & Audio"],
    dependencies=[Depends(require_control_token)],
)


class PerfModeRequest(BaseModel):
    mode: Literal["auto", "balanced", "lightweight"]


class ReclaimRequest(BaseModel):
    aggressive: bool = False
    reason: str = "hud_button"


class AudioPrefsRequest(BaseModel):
    input_device_id: Optional[str] = None
    input_device_label: Optional[str] = None
    output_device_id: Optional[str] = None
    output_device_label: Optional[str] = None
    output_volume: Optional[float] = Field(default=None, ge=0.05, le=1.0)
    prefer_a2dp_output: Optional[bool] = None


class AudioTestRequest(BaseModel):
    device_index: Optional[int] = None


@router.get("/perf/status")
async def get_perf_status(include_processes: bool = True):
    return perf_manager.get_telemetry(include_processes=include_processes)


@router.post("/perf/mode")
async def set_perf_mode(req: PerfModeRequest):
    decision = security_gateway.check_action("perf_mode", {"mode": req.mode}, source="rest_phase21")
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    return {"success": True, **perf_manager.set_mode(req.mode)}


@router.post("/perf/reclaim")
async def reclaim_memory(req: ReclaimRequest):
    decision = security_gateway.check_action("memory_reclaim", {"aggressive": req.aggressive}, source="rest_phase21")
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    return {"success": True, **perf_manager.reclaim_memory(reason=req.reason, aggressive=req.aggressive)}


@router.get("/audio/devices")
async def list_audio_devices():
    return audio_device_manager.enumerate_devices()


@router.post("/audio/preferences")
async def save_audio_preferences(req: AudioPrefsRequest):
    decision = security_gateway.check_action("audio_prefs", req.model_dump(exclude_none=True), source="rest_phase21")
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    saved = audio_device_manager.update_preferences(req.model_dump(exclude_none=True))
    return {"success": True, "preferences": saved}


@router.get("/audio/test-tone")
async def get_test_tone():
    return Response(content=build_test_chime_wav(44100), media_type="audio/wav")


@router.post("/audio/test-tone/server")
async def play_server_test_tone(req: AudioTestRequest):
    decision = security_gateway.check_action("audio_test", {"device_index": req.device_index}, source="rest_phase21")
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    return audio_device_manager.play_test_tone_server(device_index=req.device_index)


@router.get("/providers/status")
async def get_providers_summary():
    """Safe provider health & circuit-breaker summary (ZERO secret values ever returned!)."""
    from ..phase11.local_llm import local_llm_engine
    from ..phase16.connectivity import connectivity_monitor
    from ..phase18.free_providers import nvidia_provider, openrouter_provider
    from ..services.ai_failover import ai_failover
    from ..services.gemini_service import gemini_service
    from ..services.groq_service import groq_service

    return {
        "connectivity": connectivity_monitor.get_status(),
        "providers": {
            "gemini": {"configured": bool(gemini_service.is_available), "model": gemini_service.model, "breaker": ai_failover.gemini_breaker.get_status()},
            "groq": {"configured": bool(groq_service.is_available), "model": groq_service.model, "breaker": ai_failover.groq_breaker.get_status()},
            "nvidia": {**nvidia_provider.get_status(), "breaker": ai_failover.nvidia_breaker.get_status()},
            "openrouter": {**openrouter_provider.get_status(), "breaker": ai_failover.openrouter_breaker.get_status()},
            "local_qwen": local_llm_engine.get_status(),
        },
        "free_only_enforced": True,
        "secrets_exposed": False,
    }


@router.get("/logs/safe")
async def get_safe_logs():
    """Return non-secret system snapshot for the HUD Advanced Settings Logs tab."""
    from ..phase16.desktop_orb import orb_manager
    from ..phase16.identity import identity_manager
    from ..phase19.telegram_bridge import telegram_bridge
    from ..security.gateway import security_gateway as sg

    return {
        "identity": identity_manager.get_status(),
        "emergency_stopped": bool(sg.is_emergency_stopped),
        "orb": orb_manager.get_status(),
        "telegram": telegram_bridge.get_status(),
        "perf": perf_manager.get_telemetry(include_processes=False),
        "audio": {
            "active_default_output": audio_device_manager.enumerate_devices().get("active_default_output"),
            "preferences": audio_device_manager.get_preferences(),
        },
    }
