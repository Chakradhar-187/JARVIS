"""Performance telemetry and WASAPI audio session repair REST routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..phase19.telegram_bridge import telegram_bridge
from ..phase21.audio_devices import audio_device_manager
from ..phase21.perf_manager import perf_manager
from ..security.http_auth import require_control_token

router = APIRouter(
    prefix="/api/phase22",
    tags=["phase22"],
    dependencies=[Depends(require_control_token)],
)


class BoostAudioRequest(BaseModel):
    min_master_pct: Optional[int] = Field(default=75, ge=0, le=100)


@router.get("/metrics")
async def get_phase22_metrics():
    snap = perf_manager.get_telemetry(include_processes=False)
    return {
        "performance": snap,
        "telegram": telegram_bridge.get_status(),
    }


@router.post("/audio/boost-session")
async def boost_audio_sessions_route(body: Optional[BoostAudioRequest] = None):
    target = 75 if body is None else body.min_master_pct
    return audio_device_manager.boost_audio_sessions(min_master_pct=target)
