import asyncio
import json
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..phase12.unified_pipeline import (
    resolve_pre_chat_stages,
    run_unified_chat_sync,
    stream_unified_conversational,
)
from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token

router = APIRouter(
    prefix="/api/chat",
    tags=["Chat"],
    dependencies=[Depends(require_control_token)],
)


class ChatMessageModel(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    history: Optional[List[ChatMessageModel]] = []
    provider: Optional[str] = "gemini"
    camera_frame_b64: Optional[str] = None
    doc_ids: Optional[List[str]] = None


class ChatResponse(BaseModel):
    response: str
    provider: str
    language: str


@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest, raw_request: Request):
    history_dicts = [{"role": m.role, "content": m.content} for m in (request.history or [])]
    try:
        out = await run_unified_chat_sync(
            request.prompt,
            history=history_dicts,
            provider=request.provider or "gemini",
            camera_frame_b64=request.camera_frame_b64,
            doc_ids=request.doc_ids,
            abort_check=raw_request.is_disconnected,
            source="rest_chat",
        )
        return ChatResponse(
            response=out["response"],
            provider=out["provider"],
            language=out.get("language", "en"),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/stream")
async def chat_stream(request: ChatRequest, raw_request: Request):
    stream_epoch = security_gateway.stop_epoch
    history_dicts = [{"role": m.role, "content": m.content} for m in (request.history or [])]

    pre = await resolve_pre_chat_stages(
        request.prompt,
        history=history_dicts,
        camera_frame_b64=request.camera_frame_b64,
        doc_ids=request.doc_ids,
        abort_check=raw_request.is_disconnected,
        source="rest_stream",
    )
    if pre and pre.get("handled"):
        resp_text = pre.get("response", "Done, sir.")

        async def event_generator_pre():
            if pre.get("blocked"):
                yield f"data: {json.dumps({'delta': resp_text})}\n\n"
                return
            words = resp_text.split(" ")
            for i, w in enumerate(words):
                if await raw_request.is_disconnected() or security_gateway.stop_epoch != stream_epoch:
                    return
                delta = (" " if i > 0 else "") + w
                yield f"data: {json.dumps({'delta': delta})}\n\n"

        return StreamingResponse(event_generator_pre(), media_type="text/event-stream")

    async def event_generator():
        async for ev in stream_unified_conversational(
            request.prompt,
            history=history_dicts,
            provider=request.provider or "gemini",
            camera_frame_b64=request.camera_frame_b64,
            doc_ids=request.doc_ids,
            abort_check=raw_request.is_disconnected,
            source="rest_stream",
        ):
            etype = ev.get("type")
            if etype == "delta":
                yield f"data: {json.dumps({'delta': ev['delta']})}\n\n"
            elif etype == "done":
                meta = {
                    "provider": ev.get("provider"),
                    "ttft_ms": ev.get("ttft_ms"),
                    "total_ms": ev.get("total_ms"),
                }
                yield f"data: {json.dumps({'meta': meta})}\n\n"
            elif etype == "aborted":
                if ev.get("reason") == "emergency_stop":
                    yield f"data: {json.dumps({'delta': ' [EMERGENCY STOP ACTIVATED — STREAM HALTED]'})}\n\n"
                return
            elif etype == "error":
                err_msg = ev.get("error")
                yield f"data: {json.dumps({'delta': f' Error: {err_msg}'})}\n\n"
                return

    return StreamingResponse(event_generator(), media_type="text/event-stream")
