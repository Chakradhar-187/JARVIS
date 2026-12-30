"""Phase 12 Document Intelligence & Voice Health REST Routes."""

from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..security.http_auth import require_control_token
from .document_intelligence import document_intelligence

router = APIRouter(
    prefix="/api/phase12",
    tags=["Phase 12 Document Intelligence"],
    dependencies=[Depends(require_control_token)],
)


class DocumentQueryRequest(BaseModel):
    query: str = Field(..., min_length=1)
    mode: str = Field("answer", pattern="^(answer|summarize|compare|extract_requirements)$")
    doc_ids: Optional[List[str]] = None


class ActiveDocsRequest(BaseModel):
    doc_ids: List[str] = []


@router.post("/documents/upload")
async def upload_pdf(file: UploadFile = File(...)):
    raw = await file.read()
    res = document_intelligence.ingest_pdf_bytes(file.filename or "document.pdf", raw, source="rest_upload")
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "PDF upload failed"))
    return res


@router.get("/documents")
async def list_documents(active_only: bool = False):
    docs = document_intelligence.list_documents(active_only=active_only)
    return {"documents": docs, "count": len(docs)}


@router.get("/documents/{doc_id}")
async def get_document(doc_id: str):
    doc = document_intelligence.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.get("/documents/{doc_id}/page/{page_num}")
async def get_document_page(doc_id: str, page_num: int):
    page = document_intelligence.get_page(doc_id, page_num)
    if not page:
        raise HTTPException(status_code=404, detail="Document page not found")
    return page


@router.post("/documents/active")
async def set_active_documents(req: ActiveDocsRequest):
    active = document_intelligence.set_active_documents(req.doc_ids)
    return {"active_documents": active, "count": len(active)}


@router.post("/documents/query")
async def query_documents(req: DocumentQueryRequest):
    res = await document_intelligence.query_documents(
        req.query,
        mode=req.mode,
        doc_ids=req.doc_ids,
    )
    return res


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str):
    res = document_intelligence.delete_document(doc_id)
    if not res.get("success"):
        raise HTTPException(status_code=404, detail=res.get("error", "Document not found"))
    return res
