"""JARVIS Phase 8 FastAPI Routes — Persistent FTS5 Memory, Hybrid RAG & Telemetry/Traces.

All routes enforce `require_control_token` and respect SecurityGateway policy.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..security.http_auth import require_control_token
from .memory_rag import memory_rag
from .trace_store import trace_store

router = APIRouter(
    prefix="/api/phase8",
    tags=["Phase8 Memory RAG Telemetry"],
    dependencies=[Depends(require_control_token)],
)


class MemoryUpsertRequest(BaseModel):
    category: str = Field(default="info")
    key: str = Field(..., min_length=1, max_length=180)
    value: str = Field(..., min_length=1, max_length=2000)


class MemoryUpdateRequest(BaseModel):
    category: Optional[str] = None
    key: Optional[str] = None
    value: Optional[str] = None


class RagIndexRequest(BaseModel):
    path: str = Field(..., min_length=1)
    compute_embeddings: bool = False
    approved_for_cloud_embedding: bool = False
    max_files: int = Field(default=60, ge=1, le=200)


@router.get("/memory")
async def list_phase8_memories(
    limit: int = Query(100, ge=1, le=200),
    category: Optional[str] = None,
):
    items = memory_rag.memory.list_memories(limit=limit, category=category)
    history = memory_rag.memory.list_history(limit=25)
    return {
        "count": len(items),
        "memories": items,
        "history": history,
    }


@router.get("/memory/search")
async def search_phase8_memories(
    q: str = Query("", min_length=0),
    limit: int = Query(10, ge=1, le=50),
    category: Optional[str] = None,
):
    hits = memory_rag.memory.search(q, limit=limit, category=category)
    return {"query": q, "count": len(hits), "results": hits}


@router.post("/memory")
async def upsert_phase8_memory(req: MemoryUpsertRequest):
    res = memory_rag.memory.upsert_fact(
        req.category,
        req.key,
        req.value,
        trust="explicit",
        confidence=1.0,
        source="ui_api",
    )
    if res.get("status") == "blocked":
        raise HTTPException(status_code=403, detail=res.get("speech_response") or res.get("error") or "Blocked")
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Invalid memory payload")
    return res


@router.put("/memory/{memory_id}")
async def update_phase8_memory(memory_id: int, req: MemoryUpdateRequest):
    res = memory_rag.memory.update_memory_by_id(
        memory_id,
        value=req.value,
        key=req.key,
        category=req.category,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Blocked")
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Memory not found")
    return res


@router.delete("/memory/{memory_id}")
async def delete_phase8_memory(memory_id: int):
    res = memory_rag.memory.delete_memory_by_id(memory_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Memory not found")
    return res


@router.post("/rag/index")
async def index_rag_path(req: RagIndexRequest):
    res = memory_rag.knowledge.index_path(
        req.path,
        compute_embeddings=req.compute_embeddings,
        approved_for_cloud_embedding=req.approved_for_cloud_embedding,
        max_files=req.max_files,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error") or "Path blocked by security policy")
    return res


@router.get("/rag/docs")
async def list_rag_docs():
    docs = memory_rag.knowledge.list_docs()
    return {"count": len(docs), "docs": docs}


@router.delete("/rag/docs/{doc_id}")
async def delete_rag_doc(doc_id: int):
    res = memory_rag.knowledge.delete_doc(doc_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Document not found")
    return res


@router.get("/rag/search")
async def search_rag(
    q: str = Query(..., min_length=1),
    limit: int = Query(5, ge=1, le=20),
):
    hits = memory_rag.knowledge.search(q, limit=limit, use_vector=True)
    return {"query": q, "count": len(hits), "results": hits}


@router.get("/telemetry/summary")
async def get_telemetry_summary():
    from ..phase6.sandbox import windows_sandbox
    from ..services.ai_failover import ai_failover
    summary = trace_store.get_telemetry_summary()
    summary["providers"] = ai_failover.get_status()
    summary["sandbox"] = windows_sandbox.get_isolation_capabilities()
    return summary


@router.post("/telemetry/reconcile")
async def reconcile_telemetry(stale_after_sec: float = Query(180.0, ge=10.0, le=86400.0)):
    """Reconcile orphaned running traces and token total invariants."""
    return trace_store.reconcile_traces(stale_after_sec=stale_after_sec)


@router.get("/traces")
async def list_traces(
    q: Optional[str] = None,
    limit: int = Query(30, ge=1, le=100),
):
    rows = trace_store.search_traces(q, limit=limit) if (q and q.strip()) else trace_store.list_traces(limit=limit)
    return {"count": len(rows), "traces": rows}


@router.get("/traces/{trace_id}")
async def get_trace_detail(trace_id: str):
    detail = trace_store.get_trace_detail(trace_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found")
    return detail
