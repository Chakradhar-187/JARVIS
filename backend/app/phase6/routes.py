"""
JARVIS Phase 6 REST API Routes — Autonomous Software Engineering Engine.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from .agent_engine import dev_manager
from .process_manager import managed_process_manager

from ..security.http_auth import require_control_token

router = APIRouter(
    prefix="/api/phase6/dev",
    tags=["Phase6-Autonomous-Engineering"],
    dependencies=[Depends(require_control_token)],
)


class DevRunRequest(BaseModel):
    prompt: str = Field(..., min_length=5, description="Software engineering goal or project build directive")
    workspace_name: Optional[str] = Field(default=None, description="Optional workspace folder name under dev_workspaces")
    explicit_workspace_path: Optional[str] = Field(default=None, description="Optional dedicated workspace path outside core JARVIS dirs")
    max_turns: Optional[int] = Field(default=None, ge=1, le=60)
    token_budget: Optional[int] = Field(default=None, ge=4000, le=400000)
    async_mode: bool = Field(default=True, description="True starts background task and streams WS updates; False awaits completion")
    auto_wait_approval: bool = Field(default=True)


class DevCancelRequest(BaseModel):
    task_id: Optional[str] = None


@router.get("/status")
async def dev_status():
    """Return active task, recent tasks, managed dev servers, workspaces, and Windows sandbox isolation telemetry."""
    return dev_manager.get_status()


@router.get("/tasks/{task_id}")
async def dev_get_task(task_id: str):
    task = dev_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
    return task


@router.post("/run")
async def dev_run_task(req: DevRunRequest):
    if security_gateway.is_emergency_stopped():
        raise HTTPException(
            status_code=403,
            detail="Blocked: Emergency Stop is active. Reset Emergency Stop before starting engineering tasks.",
        )

    if req.async_mode:
        task = dev_manager.start_task_background(
            req.prompt,
            workspace_name=req.workspace_name,
            explicit_workspace_path=req.explicit_workspace_path,
            max_turns=req.max_turns,
            token_budget=req.token_budget,
        )
        if task.status in ("failed", "cancelled"):
            raise HTTPException(status_code=400, detail=task.error or "Failed to initialize engineering task.")
        return task.to_dict()

    task = await asyncio.to_thread(
        dev_manager.run_task_sync,
        req.prompt,
        workspace_name=req.workspace_name,
        explicit_workspace_path=req.explicit_workspace_path,
        max_turns=req.max_turns,
        token_budget=req.token_budget,
        auto_wait_approval=req.auto_wait_approval,
    )
    if task.status in ("failed", "cancelled") and not task.changed_files:
        status_code = 403 if "blocked" in (task.error or "").lower() else 400
        raise HTTPException(status_code=status_code, detail=task.error or "Engineering task aborted.")
    return task.to_dict()


@router.post("/cancel")
async def dev_cancel_task(req: Optional[DevCancelRequest] = None):
    tid = req.task_id if req else None
    return dev_manager.cancel_active_task(tid)


@router.post("/servers/{server_id}/stop")
async def dev_stop_server(server_id: str):
    return managed_process_manager.stop_server(server_id)
