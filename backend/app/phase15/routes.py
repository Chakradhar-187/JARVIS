"""Phase 15 REST Endpoints: Freefall Execution Modes (Autonomous/Guide/Preview), Optimization & Offline Matrix."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .modes import (
    execution_mode_manager,
    get_hardware_optimization_status,
    get_offline_capabilities_matrix,
    guide_user_on_screen,
    preview_planned_tools,
)

router = APIRouter(
    prefix="/api/phase15",
    tags=["Phase 15 Freefall Modes & Optimization"],
    dependencies=[Depends(require_control_token)],
)


class SetModeRequest(BaseModel):
    mode: str = Field(..., min_length=1, max_length=32)


class GuideRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=1500)
    lang: str = Field(default="auto", max_length=16)


class PreviewRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=1500)
    actions: Optional[List[Dict[str, Any]]] = None


@router.get("/status")
async def phase15_status():
    return {
        "execution_mode": execution_mode_manager.get_status(),
        "optimization": get_hardware_optimization_status(),
        "offline_capabilities": get_offline_capabilities_matrix(),
        "emergency_stop_active": security_gateway.is_emergency_stopped(),
    }


@router.post("/mode")
async def set_mode(req: SetModeRequest):
    res = execution_mode_manager.set_mode(req.mode, source="rest_api")
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Invalid mode"))
    return res


@router.post("/guide")
async def run_guide(req: GuideRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Emergency Stop is active.")
    return guide_user_on_screen(req.goal, lang=req.lang)


@router.post("/preview")
async def run_preview(req: PreviewRequest):
    return preview_planned_tools(req.goal, req.actions or [], mode="preview")


@router.get("/offline-capabilities")
async def offline_capabilities():
    return get_offline_capabilities_matrix()
