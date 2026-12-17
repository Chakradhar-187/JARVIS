"""JARVIS Phase 11 FastAPI Routes — Autonomous Browser Agent, Windows Computer Control & Offline AI."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .browser_agent import browser_agent
from .computer_agent import computer_agent
from .local_llm import local_llm_engine

router = APIRouter(
    prefix="/api/phase11",
    tags=["Phase11 Browser Computer OfflineAI"],
    dependencies=[Depends(require_control_token)],
)


class OfflineModeRequest(BaseModel):
    mode: str = Field(..., pattern="^(auto|offline|online)$")


class OfflineChatRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    max_tokens: int = Field(default=280, ge=32, le=512)
    use_rag: bool = True


class OfflinePlanRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=1000)


class OfflineFileAnalyzeRequest(BaseModel):
    file_path: str = Field(..., min_length=1, max_length=600)
    question: str = Field(default="", max_length=500)


class BrowserTaskRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=2000)
    start_url: str = Field(default="", max_length=800)
    chrome_profile: str = Field(default="", max_length=120)
    max_steps: int = Field(default=12, ge=1, le=20)
    headless: bool = False


class ComputerTaskRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=2000)
    max_steps: int = Field(default=10, ge=1, le=14)


@router.get("/status")
async def phase11_status():
    return {
        "local_llm": local_llm_engine.get_status(),
        "browser_agent": browser_agent.get_status(),
        "computer_agent": computer_agent.get_status(),
    }


@router.post("/offline/mode")
async def set_offline_mode(req: OfflineModeRequest):
    mapping = {"auto": None, "offline": True, "online": False}
    return local_llm_engine.set_offline_mode(mapping[req.mode])


@router.post("/offline/unload")
async def unload_local_llm():
    unloaded = local_llm_engine.unload_model()
    return {"success": True, "unloaded": unloaded, "status": local_llm_engine.get_status()}


@router.post("/offline/chat")
async def offline_chat(req: OfflineChatRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    res = local_llm_engine.generate_chat(req.prompt, max_tokens=req.max_tokens, use_rag=req.use_rag)
    return res


@router.post("/offline/plan")
async def offline_plan(req: OfflinePlanRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    return local_llm_engine.plan_task(req.goal)


@router.post("/offline/analyze-file")
async def offline_analyze_file(req: OfflineFileAnalyzeRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    res = local_llm_engine.analyze_file(req.file_path, req.question)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "File blocked by security policy.")
    return res


@router.post("/browser/run")
async def run_browser_task(req: BrowserTaskRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    import asyncio
    res = await asyncio.to_thread(
        browser_agent.run,
        goal=req.goal,
        start_url=req.start_url,
        chrome_profile=req.chrome_profile,
        max_steps=req.max_steps,
        headless=req.headless,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked by security policy.")
    return res


@router.post("/computer/run")
async def run_computer_task(req: ComputerTaskRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    import asyncio
    res = await asyncio.to_thread(
        computer_agent.run,
        goal=req.goal,
        max_steps=req.max_steps,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked by security policy.")
    return res


@router.get("/computer/observe")
async def observe_desktop_state():
    import asyncio
    obs = await asyncio.to_thread(computer_agent.observe_desktop, run_ocr=True, max_uia_depth=3)
    # Strip raw base64 image payload from compact JSON telemetry preview unless requested
    return {
        "screen_size": obs["screen_size"],
        "active_window": obs["active_window"],
        "uia_count": len(obs["uia_elements"]),
        "uia_elements": obs["uia_elements"][:25],
        "ocr_count": len(obs["ocr_boxes"]),
        "ocr_boxes": obs["ocr_boxes"][:25],
        "visible_windows": obs["visible_windows"],
    }
