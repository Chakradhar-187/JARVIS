"""JARVIS Phase 10 FastAPI Routes — Smart Model Routing, Offline Intelligence, Learning & Lifecycle."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.http_auth import require_control_token
from .learning import adaptive_learning
from .lifecycle import lifecycle_manager
from .offline import offline_intelligence
from .router import model_router

router = APIRouter(
    prefix="/api/phase10",
    tags=["Phase10 Routing Offline Learning"],
    dependencies=[Depends(require_control_token)],
)


class RouteAnalyzeRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    preferred_provider: str = Field(default="auto")
    has_image: bool = False


class FeedbackRequest(BaseModel):
    rating: int = Field(..., ge=-1, le=1)
    trace_id: str = Field(default="")
    query: str = Field(default="", max_length=600)
    response_preview: str = Field(default="", max_length=800)
    provider: str = Field(default="")
    model: str = Field(default="")
    comment: str = Field(default="", max_length=400)


class StartupToggleRequest(BaseModel):
    enabled: bool


@router.get("/status")
async def phase10_status():
    return {
        "router": model_router.get_status(),
        "offline": offline_intelligence.get_status(),
        "learning": adaptive_learning.get_summary(),
        "lifecycle": lifecycle_manager.get_status(),
    }


@router.post("/route/analyze")
async def analyze_route(req: RouteAnalyzeRequest):
    decision = model_router.route_query(
        req.query,
        preferred_provider=req.preferred_provider,
        has_image=req.has_image,
    )
    return decision.to_dict()


@router.post("/feedback")
async def submit_feedback(req: FeedbackRequest):
    res = adaptive_learning.record_user_feedback(
        rating=req.rating,
        trace_id=req.trace_id,
        query=req.query,
        response_preview=req.response_preview,
        provider=req.provider,
        model=req.model,
        comment=req.comment,
    )
    return res


@router.post("/learning/refresh")
async def refresh_learning():
    return adaptive_learning.refresh_strategies_from_traces()


@router.post("/offline/unload")
async def unload_offline_models():
    res = offline_intelligence.unload_models(force=True)
    hw = offline_intelligence.get_hardware_profile()
    return {"success": True, **res, "ram_available_gb": hw["ram_available_gb"]}


@router.post("/startup/toggle")
async def toggle_startup(req: StartupToggleRequest):
    res = lifecycle_manager.startup.set_enabled(req.enabled, source="phase10_hud")
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked by Emergency Stop")
    if not res.get("success"):
        raise HTTPException(status_code=500, detail=res.get("error") or "Startup toggle failed")
    return res
