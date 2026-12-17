"""
FastAPI Routes for JARVIS Phase 7 — MCP Protocol & Dynamic Reusable Skills.
Protected by `require_control_token` and enforced via `SecurityGateway`.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.http_auth import require_control_token
from .mcp_client import mcp_manager
from .mcp_registry import mcp_registry
from .skills import skill_manager

router = APIRouter(
    prefix="/api/phase7",
    tags=["Phase7-MCP-Skills"],
    dependencies=[Depends(require_control_token)],
)


class MCPConnectRequest(BaseModel):
    name: str
    transport: str = "stdio"
    command: List[str] = Field(default_factory=list)
    cwd: Optional[str] = None
    url: str = ""
    token: Optional[str] = None
    allow_loopback: bool = False
    response_timeout: float = 45.0
    approved_id: Optional[str] = None


class MCPToolCallRequest(BaseModel):
    tool: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    approved_id: Optional[str] = None


class SkillImportRequest(BaseModel):
    source_dir: str
    source_label: str = "external"
    approved_id: Optional[str] = None


class SkillRunRequest(BaseModel):
    arguments: Dict[str, Any] = Field(default_factory=dict)
    approved_id: Optional[str] = None


class SkillToggleRequest(BaseModel):
    enabled: bool = True


@router.get("/status")
async def phase7_status():
    return {
        "success": True,
        **mcp_manager.get_hud_state(),
    }


@router.get("/mcp/servers")
async def list_mcp_servers():
    return {"servers": mcp_manager.list_servers()}


@router.post("/mcp/servers/connect")
async def connect_mcp_server(req: MCPConnectRequest):
    return mcp_manager.connect_server(
        name=req.name,
        transport=req.transport,
        command=req.command,
        cwd=req.cwd,
        url=req.url,
        token=req.token,
        allow_loopback=req.allow_loopback,
        response_timeout=req.response_timeout,
        approved_id=req.approved_id,
        source="phase7_rest",
    )


@router.post("/mcp/servers/{server_name}/disconnect")
async def disconnect_mcp_server(server_name: str):
    return mcp_manager.disconnect_server(server_name, source="phase7_rest")


@router.get("/mcp/tools")
async def list_mcp_tools():
    return {"tools": [t.to_dict() for t in mcp_registry.list_tools()]}


@router.get("/mcp/tools/select")
async def select_mcp_tools(q: str = "", limit: int = 8):
    lim = max(1, min(int(limit), 30))
    return {"tools": [t.to_dict() for t in mcp_registry.select_relevant_tools(q, max_tools=lim)]}


@router.post("/mcp/tools/call")
async def call_mcp_tool(req: MCPToolCallRequest):
    return mcp_manager.call_tool(
        req.tool,
        req.arguments,
        approved_id=req.approved_id,
        source="phase7_rest",
    )


@router.get("/skills")
async def list_skills():
    return {"skills": skill_manager.list_skills()}


@router.post("/skills/import")
async def import_skill(req: SkillImportRequest):
    res = skill_manager.import_skill(
        req.source_dir,
        source_label=req.source_label,
        approved_id=req.approved_id,
        source="phase7_rest",
    )
    return {
        "success": res.success,
        "blocked": res.blocked,
        "requires_approval": res.requires_approval,
        "approval_id": res.approval_id,
        "skill_name": res.skill_name,
        "trust_tier": res.trust_tier.value,
        "scripts_disabled": res.scripts_disabled,
        "translated_tools": res.translated_tools,
        "warnings": res.warnings,
        "injection_findings": res.injection_findings,
        "error": res.error,
    }


@router.post("/skills/{skill_name}/toggle")
async def toggle_skill(skill_name: str, req: SkillToggleRequest):
    res = skill_manager.set_enabled(skill_name, req.enabled)
    mcp_manager._broadcast_status()
    return res


@router.post("/skills/{skill_name}/run")
async def run_skill(skill_name: str, req: SkillRunRequest):
    return skill_manager.run_skill(
        skill_name,
        req.arguments,
        approved_id=req.approved_id,
        source="phase7_rest",
    )


@router.delete("/skills/{skill_name}")
async def delete_skill(skill_name: str):
    res = skill_manager.remove_skill(skill_name)
    if not res.get("success") and res.get("error"):
        raise HTTPException(status_code=400 if not res.get("blocked") else 403, detail=res["error"])
    mcp_manager._broadcast_status()
    return res
