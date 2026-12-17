import asyncio
import json
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import List, Dict, Optional, Any
from ..services.gemini_service import gemini_service
from ..services.groq_service import groq_service
from ..services.parallel_ai_service import parallel_ai_service
from ..services.ai_failover import ai_failover
from ..services.speech_service import speech_service
from ..automation.intent_dispatcher import intent_dispatcher
from ..automation.pending_actions import pending_action_manager
from ..phase4.context.context_service import context_service
from ..phase6.intent_router import dispatch_engineering_chat
from ..phase8.memory_rag import memory_rag
from ..phase9.coordinator import multi_agent_coordinator
from ..phase10.router import model_router
from ..phase10.lifecycle import lifecycle_manager
from ..security.gateway import security_gateway
from ..config import settings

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

class ChatResponse(BaseModel):
    response: str
    provider: str
    language: str


async def _resolve_screen_vision(action_res: Dict[str, Any], user_prompt: str) -> tuple[str, str]:
    """Resolve captured screen/camera analysis offline (RapidOCR + Qwen) or online (Gemini)."""
    from ..phase11.local_llm import local_llm_engine

    if local_llm_engine.is_effectively_offline():
        txt = await asyncio.to_thread(
            local_llm_engine.describe_screen_offline,
            action_res.get("prompt", user_prompt),
            action_res.get("image_b64", ""),
            action_res.get("active_window") or "",
        )
        return txt, "local_ocr_vision"
    txt = await gemini_service.generate_vision_response(
        action_res.get("prompt", user_prompt),
        action_res["image_b64"],
        mime_type=action_res.get("mime_type", "image/jpeg"),
        active_window_title=action_res.get("active_window"),
    )
    return txt, "gemini_vision"

@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest):
    req_low = (request.prompt or "").lower().strip()
    is_reset_cmd = any(w in req_low for w in ["reset emergency stop", "clear emergency stop", "resume automations", "resume systems"])

    # 0. Check Emergency Stop BEFORE pending resolution or dispatching
    if security_gateway.is_emergency_stopped() and not is_reset_cmd:
        # Allow emergency_stop confirmation text cleanly; block actions/automation bypasses
        block_res = intent_dispatcher.try_dispatch(
            request.prompt,
            camera_frame_b64=request.camera_frame_b64,
            history=[{"role": m.role, "content": m.content} for m in (request.history or [])],
        )
        if block_res and (block_res.get("blocked") or block_res.get("handled")):
            return ChatResponse(
                response=block_res.get("speech_response", "Blocked: Emergency Stop is active, sir."),
                provider="security_gateway",
                language="en",
            )

    # 0b. Check for pending action (profile selection, etc.)
    if pending_action_manager.has_pending():
        resolved = pending_action_manager.resolve_pending(request.prompt)
        if resolved and resolved.get("handled"):
            return ChatResponse(
                response=resolved.get("speech_response", "Profile selected, sir."),
                provider="automation_dispatcher",
                language="en"
            )

    history_dicts = [{"role": m.role, "content": m.content} for m in (request.history or [])]

    # 1a. Phase 6 Autonomous Software Engineering Agent Routing
    eng_res = dispatch_engineering_chat(request.prompt)
    if eng_res and eng_res.get("handled"):
        prov = "security_gateway" if eng_res.get("blocked") else "phase6_engineering_agent"
        return ChatResponse(
            response=eng_res.get("speech_response", "Autonomous engineering task started, sir."),
            provider=prov,
            language="en",
        )

    # 1a-p9. Phase 9 Deep Research / Persistent Scheduling / Monitoring / Proactive Coordinator
    p9_res = multi_agent_coordinator.try_route_chat(request.prompt)
    if p9_res and p9_res.get("handled"):
        prov = "security_gateway" if p9_res.get("blocked") else "phase9_coordinator"
        return ChatResponse(
            response=p9_res.get("speech_response", "Phase 9 workflow completed, sir."),
            provider=prov,
            language="en",
        )

    # 1b. Check for universal desktop and browser automation intents
    auto_res = intent_dispatcher.try_dispatch(
        request.prompt,
        camera_frame_b64=request.camera_frame_b64,
        history=history_dicts,
    )
    if auto_res and auto_res.get("handled"):
        if auto_res.get("action") == "screen_analyze" and auto_res.get("image_b64"):
            vision_resp, vision_prov = await _resolve_screen_vision(auto_res, request.prompt)
            intent_dispatcher.record_assistant_reply(vision_resp)
            return ChatResponse(response=vision_resp, provider=vision_prov, language="en")
        resp_text = auto_res.get("speech_response", "Directive executed successfully, sir.")
        return ChatResponse(response=resp_text, provider="automation_dispatcher", language="en")

    # 1b. Tier-2 Native LLM Function/Tool Calling (Gemini types.Tool -> Groq OpenAI tools)
    tier2_res = await intent_dispatcher.try_ai_dispatch(
        request.prompt,
        history=history_dicts,
        camera_frame_b64=request.camera_frame_b64,
    )
    if tier2_res and tier2_res.get("handled"):
        if tier2_res.get("blocked"):
            return ChatResponse(
                response=tier2_res.get("speech_response", "Blocked by security policy, sir."),
                provider="security_gateway",
                language="en",
            )
        if tier2_res.get("action") == "screen_analyze" and tier2_res.get("image_b64"):
            vision_resp, vision_prov = await _resolve_screen_vision(tier2_res, request.prompt)
            intent_dispatcher.record_assistant_reply(vision_resp)
            return ChatResponse(response=vision_resp, provider=vision_prov, language="en")
        return ChatResponse(
            response=tier2_res.get("speech_response", "Directive executed successfully, sir."),
            provider=tier2_res.get("via_tool_caller", "automation_tool_caller"),
            language="en",
        )

    # Context enrichment (active window + Phase 8 FTS5 memory & hybrid RAG knowledge)
    enriched_prompt = context_service.enrich_prompt(request.prompt)
    mem_ctx, _citations = memory_rag.build_context_block(request.prompt)
    if mem_ctx:
        enriched_prompt = f"{mem_ctx}\n\n{enriched_prompt}"

    # Check Phase 10 short-TTL deduplication cache for identical idempotent prompts
    cached = model_router.check_response_cache(request.prompt, history_len=len(history_dicts))
    if cached:
        c_resp, c_prov = cached
        intent_dispatcher.record_assistant_reply(c_resp)
        return ChatResponse(response=c_resp, provider=f"{c_prov}_cached", language="en")

    pref = (request.provider or "gemini").lower()
    if pref != "parallel":
        route_dec = model_router.route_query(
            request.prompt,
            preferred_provider=("auto" if pref == "gemini" else pref),
            has_image=bool(request.camera_frame_b64),
            history_len=len(history_dicts),
        )
        if route_dec.selected_provider in ("gemini", "groq", "local_llama", "ollama", "offline_local"):
            pref = route_dec.selected_provider
    if pref == "parallel":
        parallel_res = await parallel_ai_service.generate_parallel_response(enriched_prompt, history_dicts)
        if parallel_res.get("success"):
            intent_dispatcher.record_assistant_reply(parallel_res["response"])
            memory_rag.record_turn_async(request.prompt, parallel_res["response"], source="rest_chat")
            return ChatResponse(
                response=parallel_res["response"],
                provider=f"parallel_{parallel_res['selected_provider']}",
                language="en"
            )
        raise HTTPException(
            status_code=503,
            detail=parallel_res.get("selection_reason", "All AI providers failed.")
        )

    # 2. Circuit-breaker stateful failover (Primary Gemini -> Secondary Groq -> Offline Fallback)
    failover_res = await ai_failover.generate_async(
        enriched_prompt,
        history=history_dicts,
        preferred_provider=pref,
        session_id="rest_chat",
    )
    if failover_res.get("success"):
        prov_tag = failover_res["provider"]
        if failover_res.get("failed_over"):
            prov_tag = f"{prov_tag}_failover"
        intent_dispatcher.record_assistant_reply(failover_res["response"])
        model_router.store_response_cache(request.prompt, failover_res["response"], prov_tag)
        memory_rag.record_turn_async(request.prompt, failover_res["response"], source="rest_chat")
        lifecycle_manager.reclaim_memory_if_needed()
        return ChatResponse(
            response=failover_res["response"],
            provider=prov_tag,
            language="en"
        )
    raise HTTPException(
        status_code=503,
        detail=failover_res.get("error", "All AI providers failed.")
    )

@router.post("/stream")
async def chat_stream(request: ChatRequest):
    stream_epoch = security_gateway.stop_epoch
    # ── 0. PENDING ACTIONS: Profile selection answers & WhatsApp confirmations ──
    if pending_action_manager.has_pending():
        resolved = pending_action_manager.resolve_pending(request.prompt)
        if resolved and resolved.get("handled"):
            resp_text = resolved.get("speech_response", "Done, sir.")
            async def event_generator_pending():
                words = resp_text.split(" ")
                for i, w in enumerate(words):
                    delta = (" " if i > 0 else "") + w
                    yield f"data: {json.dumps({'delta': delta})}\n\n"
                return
            return StreamingResponse(event_generator_pending(), media_type="text/event-stream")

    history_dicts = [{"role": m.role, "content": m.content} for m in (request.history or [])]

    # ── 1a. PHASE 6 ENGINEERING ENGINE: Complex Full-Stack App / Project Builds ──
    eng_res = dispatch_engineering_chat(request.prompt)
    if eng_res and eng_res.get("handled"):
        resp_text = eng_res.get("speech_response", "Autonomous engineering pipeline initialized, sir.")
        async def event_generator_eng():
            words = resp_text.split(" ")
            for i, w in enumerate(words):
                delta = (" " if i > 0 else "") + w
                yield f"data: {json.dumps({'delta': delta})}\n\n"
            return
        return StreamingResponse(event_generator_eng(), media_type="text/event-stream")

    # ── 1b. AUTOMATION INTENT: Local deterministic dispatch (< 1ms) ──
    auto_res = intent_dispatcher.try_dispatch(
        request.prompt,
        camera_frame_b64=request.camera_frame_b64,
        history=history_dicts,
    )
    if auto_res and auto_res.get("handled"):
        if auto_res.get("action") == "screen_analyze" and auto_res.get("image_b64"):
            resp_text, _ = await _resolve_screen_vision(auto_res, request.prompt)
            intent_dispatcher.record_assistant_reply(resp_text)
        else:
            resp_text = auto_res.get("speech_response", "Directive executed successfully, sir.")
        async def event_generator_auto():
            words = resp_text.split(" ")
            for i, w in enumerate(words):
                delta = (" " if i > 0 else "") + w
                yield f"data: {json.dumps({'delta': delta})}\n\n"
            return
        return StreamingResponse(event_generator_auto(), media_type="text/event-stream")

    # ── 2. TIER-2 AI DISPATCH: Native LLM Function/Tool Calling (Gemini -> Groq) ──
    tier2_res = await intent_dispatcher.try_ai_dispatch(
        request.prompt,
        history=history_dicts,
        camera_frame_b64=request.camera_frame_b64,
    )
    if tier2_res and tier2_res.get("handled"):
        if tier2_res.get("blocked"):
            blk_text = tier2_res.get("speech_response", "Blocked by security policy, sir.")
            async def event_generator_blocked():
                yield f"data: {json.dumps({'delta': blk_text})}\n\n"
                return
            return StreamingResponse(event_generator_blocked(), media_type="text/event-stream")
        if tier2_res.get("action") == "screen_analyze" and tier2_res.get("image_b64"):
            resp_text, _ = await _resolve_screen_vision(tier2_res, request.prompt)
            intent_dispatcher.record_assistant_reply(resp_text)
        else:
            resp_text = tier2_res.get("speech_response", "Action complete, sir.")
        async def event_generator_ai_dispatch():
            words = resp_text.split(" ")
            for i, w in enumerate(words):
                delta = (" " if i > 0 else "") + w
                yield f"data: {json.dumps({'delta': delta})}\n\n"
            return
        return StreamingResponse(event_generator_ai_dispatch(), media_type="text/event-stream")

    # ── 3. CONVERSATIONAL AI: Stateful circuit-breaker failover stream (Gemini -> Groq -> Offline) ──
    pref = (request.provider or "gemini").lower()
    stream_prompt = request.prompt
    mem_ctx, _ = memory_rag.build_context_block(request.prompt)
    if mem_ctx:
        stream_prompt = f"{mem_ctx}\n\nUser request:\n{request.prompt}"

    cached_s = model_router.check_response_cache(request.prompt, history_len=len(history_dicts))
    if cached_s:
        c_resp, _c_prov = cached_s
        intent_dispatcher.record_assistant_reply(c_resp)
        async def event_generator_cached():
            words = c_resp.split(" ")
            for i, w in enumerate(words):
                delta = (" " if i > 0 else "") + w
                yield f"data: {json.dumps({'delta': delta})}\n\n"
                await asyncio.sleep(0.004)
            return
        return StreamingResponse(event_generator_cached(), media_type="text/event-stream")

    route_dec = model_router.route_query(
        request.prompt,
        preferred_provider=("auto" if pref in ("gemini", "parallel") else pref),
        has_image=bool(request.camera_frame_b64),
        history_len=len(history_dicts),
    )
    if pref != "parallel" and route_dec.selected_provider in ("gemini", "groq", "local_llama", "offline_local"):
        pref = route_dec.selected_provider

    async def event_generator():
        if pref == "parallel":
            parallel_res = await parallel_ai_service.generate_parallel_response(stream_prompt, history_dicts)
            if parallel_res.get("success"):
                full_text = parallel_res["response"]
                intent_dispatcher.record_assistant_reply(full_text)
                memory_rag.record_turn_async(request.prompt, full_text, source="rest_stream")
                words = full_text.split(" ")
                for i, w in enumerate(words):
                    delta = (" " if i > 0 else "") + w
                    yield f"data: {json.dumps({'delta': delta})}\n\n"
                    await asyncio.sleep(0.008)
            else:
                err = parallel_res.get("selection_reason", "AI generation failed.")
                yield f"data: {json.dumps({'delta': f' Error: {err}'})}\n\n"
            return

        streamed_parts: List[str] = []
        t_start = asyncio.get_running_loop().time()
        try:
            async for delta in ai_failover.stream_with_failover(
                stream_prompt,
                history=history_dicts,
                preferred_provider=pref,
                session_id="rest_stream",
            ):
                if security_gateway.stop_epoch != stream_epoch or security_gateway.is_emergency_stopped():
                    yield f"data: {json.dumps({'delta': ' [EMERGENCY STOP ACTIVATED — STREAM HALTED]'})}\n\n"
                    return
                streamed_parts.append(delta)
                yield f"data: {json.dumps({'delta': delta})}\n\n"
            full_streamed = "".join(streamed_parts).strip()
            if full_streamed:
                intent_dispatcher.record_assistant_reply(full_streamed)
                model_router.store_response_cache(request.prompt, full_streamed, route_dec.selected_provider)
                memory_rag.record_turn_async(request.prompt, full_streamed, source="rest_stream")
                try:
                    from ..phase10.learning import adaptive_learning

                    adaptive_learning.record_interaction_eval(
                        query=request.prompt,
                        response_text=full_streamed,
                        provider=route_dec.selected_provider,
                        model=route_dec.selected_model,
                        latency_sec=max(0.05, asyncio.get_running_loop().time() - t_start),
                        category=route_dec.complexity.category,
                        succeeded=True,
                    )
                except Exception:
                    pass
                lifecycle_manager.reclaim_memory_if_needed()
        except Exception as exc:
            yield f"data: {json.dumps({'delta': f' Error: {exc}'})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
