"""Phase 14 REST Endpoints: ChangeGate, Compact UIA #N Indexer & Intelligent Windows Agent."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .change_gate import change_gate
from .intelligent_agent import intelligent_windows_agent
from .uia_indexer import uia_indexer

router = APIRouter(
    prefix="/api/phase14",
    tags=["Phase 14 Intelligent Windows Automation"],
    dependencies=[Depends(require_control_token)],
)


class WindowsAgentRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=2000)
    max_steps: int = Field(default=10, ge=1, le=14)
    max_retries_per_step: int = Field(default=2, ge=0, le=3)
    use_attached_pdf: bool = False


@router.get("/status")
async def phase14_status():
    return intelligent_windows_agent.get_status()


@router.get("/change-gate/status")
async def change_gate_status():
    return change_gate.get_status()


@router.post("/change-gate/capture")
async def change_gate_capture(force: bool = Query(default=False)):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Emergency Stop is active.")
    snap, _ = change_gate.capture(force=force)
    if snap is None:
        raise HTTPException(status_code=403, detail="Capture blocked.")
    return {"snapshot": snap.to_meta()}


@router.get("/uia/snapshot")
async def uia_snapshot(
    hwnd: Optional[int] = Query(default=None),
    max_depth: int = Query(default=5, ge=1, le=8),
    max_elements: int = Query(default=55, ge=5, le=100),
):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Emergency Stop is active.")
    snap = uia_indexer.snapshot(hwnd=hwnd, max_depth=max_depth, max_elements=max_elements)
    return snap.to_dict()


@router.post("/agent/run")
async def run_windows_agent(req: WindowsAgentRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(status_code=403, detail="Emergency Stop is active.")
    pdf_ctx = ""
    if req.use_attached_pdf:
        from ..phase12.document_intelligence import document_intelligence

        docs = document_intelligence.list_documents(active_only=True)
        if docs:
            q_res = document_intelligence.query_documents_sync(req.goal, mode="extract_requirements")
            pdf_ctx = str(q_res.get("speech_response") or q_res.get("answer") or "")[:1600]
    res = intelligent_windows_agent.run(
        goal=req.goal,
        max_steps=req.max_steps,
        max_retries_per_step=req.max_retries_per_step,
        attached_pdf_context=pdf_ctx,
    )
    return res


@router.post("/agent/cancel")
async def cancel_windows_agent():
    intelligent_windows_agent.cancel()
    return {"success": True, "message": "Phase 14 Windows automation agent cancellation requested, sir."}
