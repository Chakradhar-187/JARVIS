"""JARVIS Phase 4 — File Intelligence API Routes"""
import logging
from fastapi import APIRouter, Depends
from ...security.http_auth import require_control_token
from pydantic import BaseModel
from typing import Optional, List
from .file_service import file_service

logger = logging.getLogger("jarvis.files.routes")
router = APIRouter(
    prefix="/api/phase4/files",
    tags=["Phase4-Files"],
    dependencies=[Depends(require_control_token)],
)

from ...security.gateway import security_gateway

class SearchRequest(BaseModel):
    query: str
    extensions: Optional[List[str]] = None

class OpenRequest(BaseModel):
    path: str
    approved_id: Optional[str] = None

@router.post("/search")
async def search_files(req: SearchRequest):
    return security_gateway.execute_guarded(
        "file_find",
        {"query": req.query},
        lambda: file_service.find_file(req.query),
        source="rest_phase4_files",
    )

@router.get("/read")
async def read_file(path: str):
    return security_gateway.execute_guarded(
        "file_read",
        {"path": path},
        lambda: file_service.read_file(path),
        source="rest_phase4_files",
    )

@router.get("/summarize")
async def summarize_file(path: str):
    return security_gateway.execute_guarded(
        "file_summarize",
        {"path": path},
        lambda: file_service.summarize_file(path),
        source="rest_phase4_files",
    )

@router.post("/open")
async def open_file(req: OpenRequest):
    return security_gateway.execute_guarded(
        "file_open",
        {"path": req.path},
        lambda: file_service.open_file(req.path),
        source="rest_phase4_files",
        approved_id=req.approved_id,
    )
