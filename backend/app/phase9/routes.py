"""
JARVIS Phase 9 FastAPI Routes — Persistent Scheduler, Checkpoints, Deep Research,
Proactive Intelligence & Multi-Agent Coordination (`/api/phase9/*`).

All routes strictly enforce `require_control_token` and `SecurityGateway`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .coordinator import multi_agent_coordinator
from .deep_research import deep_research_agent
from .proactive import proactive_assistant
from .scheduler import persistent_scheduler

router = APIRouter(
    prefix="/api/phase9",
    tags=["Phase9-Persistent-Research-Proactive"],
    dependencies=[Depends(require_control_token)],
)


class ScheduleJobRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    job_type: str = Field(default="reminder")
    payload: Dict[str, Any] = Field(default_factory=dict)
    schedule_text: Optional[str] = None
    schedule_kind: Optional[str] = None
    schedule_expr: Optional[str] = None
    next_run_at: Optional[float] = None
    max_runs: Optional[int] = Field(default=None, ge=0, le=10000)
    token_budget: int = Field(default=40000, ge=1000, le=300000)
    timeout_sec: int = Field(default=120, ge=5, le=600)
    max_retries: int = Field(default=1, ge=0, le=5)
    missed_policy: str = Field(default="run_once")


class DeepResearchRequest(BaseModel):
    topic: str = Field(..., min_length=3, max_length=400)
    seed_urls: Optional[List[str]] = None
    max_sources: int = Field(default=6, ge=1, le=12)
    generate_pdf: bool = False
    pdf_output_dir: Optional[str] = None
    checkpointed: bool = False


class WebsiteMonitorRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=8, max_length=500)
    interval_sec: int = Field(default=300, ge=15, le=86400)
    schedule_job: bool = True


class ProactiveConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    opt_in: Optional[Dict[str, bool]] = None
    quiet_hours: Optional[Dict[str, Any]] = None


class SpeechStateRequest(BaseModel):
    speech_busy: bool


class AgentDelegateRequest(BaseModel):
    specialist: str = Field(..., min_length=2, max_length=40)
    goal: str = Field(..., min_length=3, max_length=500)
    params: Dict[str, Any] = Field(default_factory=dict)


@router.get("/status")
async def phase9_status():
    """Return active agents, scheduled jobs, checkpoints, research reports & proactive state."""
    return {
        "success": True,
        "emergency_stop_active": security_gateway.is_emergency_stopped(),
        **multi_agent_coordinator.get_hud_state(),
    }


@router.get("/jobs")
async def list_scheduled_jobs(status: Optional[str] = None, limit: int = Query(50, ge=1, le=200)):
    return {
        "jobs": persistent_scheduler.list_jobs(status=status, limit=limit),
        "executions": persistent_scheduler.list_executions(limit=30),
    }


@router.post("/jobs")
async def create_scheduled_job(req: ScheduleJobRequest):
    res = persistent_scheduler.schedule_job(
        name=req.name,
        job_type=req.job_type,
        payload=req.payload,
        schedule_text=req.schedule_text,
        schedule_kind=req.schedule_kind,
        schedule_expr=req.schedule_expr,
        next_run_at=req.next_run_at,
        max_runs=req.max_runs,
        token_budget=req.token_budget,
        timeout_sec=req.timeout_sec,
        max_retries=req.max_retries,
        missed_policy=req.missed_policy,
        created_by="rest_api",
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    return res


@router.post("/jobs/{job_id}/pause")
async def pause_scheduled_job(job_id: str):
    res = persistent_scheduler.pause_job(job_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Job not found")
    return res


@router.post("/jobs/{job_id}/resume")
async def resume_scheduled_job(job_id: str):
    res = persistent_scheduler.resume_job(job_id)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Job not found")
    return res


@router.post("/jobs/{job_id}/cancel")
async def cancel_scheduled_job(job_id: str):
    res = persistent_scheduler.cancel_job(job_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Job not found")
    return res


@router.post("/jobs/{job_id}/retry")
async def retry_scheduled_job(job_id: str):
    res = persistent_scheduler.retry_job(job_id)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Job not found")
    return res


@router.post("/scheduler/tick")
async def tick_scheduler_once(synchronous: bool = True):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    count = await asyncio.to_thread(persistent_scheduler.tick_once, synchronous=synchronous)
    return {"success": True, "dispatched": count}


@router.get("/checkpoints")
async def list_checkpoints():
    return {"checkpoints": persistent_scheduler.list_checkpoint_tasks(limit=30)}


@router.post("/checkpoints/{task_id}/pause")
async def pause_checkpoint(task_id: str):
    res = persistent_scheduler.pause_checkpoint_task(task_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Checkpoint task not found")
    return res


@router.post("/checkpoints/{task_id}/resume")
async def resume_checkpoint(task_id: str):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    return await asyncio.to_thread(persistent_scheduler.run_checkpoint_task, task_id)


@router.post("/checkpoints/{task_id}/cancel")
async def cancel_checkpoint(task_id: str):
    res = persistent_scheduler.cancel_checkpoint_task(task_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Checkpoint task not found")
    return res


@router.post("/research")
async def run_deep_research(req: DeepResearchRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Blocked: Emergency Stop is active.")
    if req.checkpointed:
        cp = persistent_scheduler.create_checkpoint_task(
            task_type="deep_research",
            title=f"Research: {req.topic[:100]}",
            steps=[
                {"name": "plan", "action": "plan"},
                {"name": "gather", "action": "gather"},
                {"name": "synthesize", "action": "synthesize"},
            ],
            initial_state={"topic": req.topic, "seed_urls": req.seed_urls or [], "max_sources": req.max_sources},
        )
        res = await asyncio.to_thread(persistent_scheduler.run_checkpoint_task, cp["task_id"])
        return {"success": res.get("success"), "checkpoint": res.get("checkpoint")}

    res = await asyncio.to_thread(
        deep_research_agent.run_research,
        req.topic,
        seed_urls=req.seed_urls,
        max_sources=req.max_sources,
        generate_pdf=req.generate_pdf,
        pdf_output_dir=req.pdf_output_dir,
        source="rest_phase9",
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked")
    return res


@router.get("/research/reports")
async def list_research_reports():
    return {"reports": deep_research_agent.list_reports(limit=25)}


@router.get("/research/reports/{report_id}")
async def get_research_report(report_id: str):
    rep = deep_research_agent.get_report(report_id)
    if not rep:
        raise HTTPException(status_code=404, detail="Research report not found")
    return rep


@router.post("/research/reports/{report_id}/pdf")
async def export_research_pdf(report_id: str, output_dir: Optional[str] = None):
    res = deep_research_agent.export_report_pdf(report_id, output_dir=output_dir)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked")
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Report not found")
    return res


@router.get("/proactive/config")
async def get_proactive_config():
    return proactive_assistant.get_config()


@router.post("/proactive/config")
async def update_proactive_config(req: ProactiveConfigRequest):
    return proactive_assistant.update_config(
        enabled=req.enabled,
        opt_in=req.opt_in,
        quiet_hours=req.quiet_hours,
    )


@router.post("/proactive/speech-state")
async def update_speech_state(req: SpeechStateRequest):
    return proactive_assistant.set_speech_busy(req.speech_busy)


@router.post("/proactive/briefing")
async def trigger_daily_briefing(include_gmail: Optional[bool] = None, announce: bool = True):
    res = await asyncio.to_thread(proactive_assistant.generate_daily_briefing, include_gmail=include_gmail, announce=announce)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    return res


@router.post("/proactive/gmail-summary")
async def trigger_gmail_summary(announce: bool = True):
    res = await asyncio.to_thread(proactive_assistant.check_gmail_summary, announce=announce)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    return res


@router.get("/proactive/notifications")
async def list_proactive_notifications():
    return {"notifications": proactive_assistant.list_notifications(limit=30)}


@router.post("/proactive/notifications/flush")
async def flush_proactive_notifications():
    delivered = proactive_assistant.flush_pending_voice_queue()
    return {"success": True, "delivered_count": len(delivered), "delivered": delivered}


@router.post("/proactive/notifications/{notif_id}/dismiss")
async def dismiss_proactive_notification(notif_id: str):
    return proactive_assistant.dismiss_notification(notif_id)


@router.get("/monitors")
async def list_monitors():
    return {"monitors": proactive_assistant.list_website_monitors()}


@router.post("/monitors")
async def create_monitor(req: WebsiteMonitorRequest):
    res = await asyncio.to_thread(
        proactive_assistant.add_website_monitor,
        name=req.name,
        url=req.url,
        interval_sec=req.interval_sec,
        schedule_job=req.schedule_job,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked")
    return res


@router.post("/monitors/{monitor_id}/check")
async def check_monitor_now(monitor_id: str):
    res = await asyncio.to_thread(proactive_assistant.check_website_monitor, monitor_id)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked")
    return res


@router.post("/agents/delegate")
async def delegate_agent(req: AgentDelegateRequest):
    res = await asyncio.to_thread(
        multi_agent_coordinator.delegate,
        specialist=req.specialist,
        goal=req.goal,
        params=req.params,
        source="rest_phase9_delegate",
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("speech_response") or "Blocked")
    return res
