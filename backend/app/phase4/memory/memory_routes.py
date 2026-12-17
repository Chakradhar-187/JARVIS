"""
JARVIS Phase 4 — Memory Routes
FastAPI router exposing the long-term memory service via REST endpoints.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from ...security.http_auth import require_control_token
from pydantic import BaseModel, Field
from typing import Optional

from app.phase4.memory.memory_service import (
    remember,
    recall,
    recall_category,
    forget,
    list_all,
    get_summary,
    VALID_CATEGORIES,
)

router = APIRouter(
    prefix="/api/phase4/memory",
    tags=["Phase4 Memory"],
    dependencies=[Depends(require_control_token)],
)


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------


class RememberRequest(BaseModel):
    category: str = Field(..., description=f"One of: {sorted(VALID_CATEGORIES)}")
    key: str = Field(..., min_length=1, description="Unique memory key")
    value: str = Field(..., min_length=1, description="Value to store")


class RememberResponse(BaseModel):
    status: Optional[str] = None
    action: Optional[str] = None
    key: Optional[str] = None
    needs_permission: Optional[bool] = None
    speech_response: Optional[str] = None
    message: Optional[str] = None


class ForgetResponse(BaseModel):
    status: str
    deleted: bool
    key: str


class SummaryResponse(BaseModel):
    summary: str


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("/remember", response_model=RememberResponse, summary="Store a memory")
async def remember_endpoint(body: RememberRequest):
    """
    Store or update a memory (enforced via SecurityGateway & injection scanner).
    """
    from app.security.gateway import security_gateway
    gate = security_gateway.check_action(
        "memory_remember",
        {"key": body.key, "value": body.value, "category": body.category},
        source="rest_phase4_memory",
    )
    if gate.blocked:
        raise HTTPException(status_code=403, detail=gate.reason)
    result = remember(body.category, body.key, body.value)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@router.get("/recall", summary="Search memories")
async def recall_endpoint(
    q: str = Query(..., description="Search term (fuzzy match on key and value)"),
    limit: int = Query(5, ge=1, le=50, description="Max results to return"),
):
    """Fuzzy-search stored memories by key or value."""
    results = recall(q, limit=limit)
    return {"results": results, "count": len(results)}


@router.get("/list", summary="List all memories")
async def list_endpoint():
    """Return all stored memories, most recently accessed first."""
    memories = list_all()
    return {"memories": memories, "count": len(memories)}


@router.delete("/forget/{key}", summary="Delete a memory")
async def forget_endpoint(key: str, approved_id: Optional[str] = Query(None)):
    """
    Delete a memory by its key (enforced by SecurityGateway & tiered approval).
    """
    from app.security.gateway import security_gateway
    res = security_gateway.execute_guarded(
        "memory_forget",
        {"key": key},
        lambda: forget(key),
        source="rest_phase4_memory",
        approved_id=approved_id,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("reason") or "Blocked by security policy")
    return res


@router.get("/summary", response_model=SummaryResponse, summary="Memory summary")
async def summary_endpoint():
    """Return a human-readable summary of everything JARVIS remembers."""
    return {"summary": get_summary()}
