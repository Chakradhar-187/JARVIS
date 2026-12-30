"""
Phase 12 Unified Intelligence Pipeline.

Consolidates REST (`POST /api/chat`), SSE streaming (`POST /api/chat/stream`), and WebSocket
(`ws` 'chat') onto ONE identical, fail-closed intelligence pipeline:
- Top-level Emergency Stop enforcement across all entry points
- Context-aware pending action resolution & topic-shift escape
- Conceptual vs. action separation (Phase 6/9 safe routing)
- High-precision deterministic shortcuts -> Universal Semantic Multi-Tool Dispatcher
- Unified context enrichment (active window + Phase 8 memory/RAG + attached PDFs)
- Request disconnect / cancellation propagation & circuit-breaker failover streaming
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional

from ..automation.intent_dispatcher import intent_dispatcher
from ..automation.pending_actions import pending_action_manager
from ..phase4.context.context_service import context_service
from ..phase6.intent_router import dispatch_engineering_chat
from ..phase8.memory_rag import memory_rag
from ..phase9.coordinator import multi_agent_coordinator
from ..phase10.lifecycle import lifecycle_manager
from ..phase10.router import model_router
from ..security.gateway import security_gateway
from ..services.ai_failover import ai_failover
from ..services.gemini_service import gemini_service
from ..services.parallel_ai_service import parallel_ai_service
from ..services.speech_service import speech_service
from .document_intelligence import document_intelligence

logger = logging.getLogger("jarvis.phase12.pipeline")


_ACTION_TOOL_HINT_RE = re.compile(
    r"\b(?:open|launch|start|close|quit|exit|shut|shutdown|restart|lock|sleep|screenshot|capture|"
    r"screen|camera|webcam|see\s+me|holding|look\s+at|volume|sound|mute|unmute|brightness|dim|"
    r"brighten|whatsapp|message|text\s+him|text\s+her|call|gmail|email|mail|inbox|unread|"
    r"notepad|write\s+in|type\s+|paste|line\s+\d|clear\s+notes|youtube|play\s+|pause|resume|"
    r"skip\s+ad|forward|rewind|chrome|browser|tab|profile|search\s+for|navigate|click|scroll|"
    r"type|fill|upload|download|remember|recall|forget|memory|file|folder|directory|pdf|document|"
    r"summary\s+of|page\s+\d|remind|alarm|timer|schedule|research|weather|temperature|forecast|"
    r"time|date|calculate|math|compute|build|create\s+(?:a|the)?\s*(?:app|site|website|project)|"
    r"analyze\s+file|read\s+file|run\s+|execute|install|focus|minimize|maximize|switch\s+to)\b",
    re.IGNORECASE,
)


def _should_skip_tool_llm_probe(
    prompt: str,
    camera_frame_b64: Optional[str],
    doc_ids: Optional[List[str]],
) -> bool:
    """Skip slow non-streaming LLM tool-schema probing on pure conversational English queries."""
    if camera_frame_b64 or (doc_ids and len(doc_ids) > 0):
        return False
    if document_intelligence.list_documents(active_only=True):
        return False
    txt = (prompt or "").strip()
    if not txt or len(txt) > 320:
        return False
    return not bool(_ACTION_TOOL_HINT_RE.search(txt))


def _is_reset_estop(prompt: str) -> bool:
    low = (prompt or "").lower().strip()
    return any(w in low for w in ("reset emergency stop", "clear emergency stop", "resume automations", "resume systems"))


async def _resolve_vision(action_res: Dict[str, Any], user_prompt: str) -> tuple[str, str]:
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


def _build_enriched_prompt(prompt: str, *, doc_ids: Optional[List[str]] = None) -> str:
    """Assemble consistent grounded prompt: attached PDFs (untrusted) + Phase 8 Memory/RAG + active window."""
    sections: List[str] = []
    try:
        pdf_ctx = document_intelligence.build_prompt_context(prompt, doc_ids=doc_ids)
        if pdf_ctx:
            sections.append(pdf_ctx)
    except Exception as exc:
        logger.debug("PDF context enrichment skipped: %s", exc)

    try:
        mem_ctx, _citations = memory_rag.build_context_block(prompt)
        if mem_ctx:
            sections.append(mem_ctx)
    except Exception as exc:
        logger.debug("Memory/RAG enrichment skipped: %s", exc)

    try:
        win_enriched = context_service.enrich_prompt(prompt)
    except Exception:
        win_enriched = prompt

    if not sections:
        return win_enriched
    return "\n\n".join(sections) + f"\n\n{win_enriched}"


async def _eval_abort(abort_check: Any, start_epoch: int) -> Optional[str]:
    if security_gateway.stop_epoch != start_epoch or security_gateway.is_emergency_stopped():
        return "emergency_stop"
    if callable(abort_check):
        val = abort_check()
        if asyncio.iscoroutine(val):
            val = await val
        if val:
            return "cancelled"
    return None


async def resolve_pre_chat_stages(
    prompt: str,
    *,
    history: List[Dict[str, str]],
    camera_frame_b64: Optional[str] = None,
    doc_ids: Optional[List[str]] = None,
    abort_check: Any = None,
    source: str = "chat",
) -> Optional[Dict[str, Any]]:
    """
    Execute unified ordered pipeline stages before conversational AI synthesis.
    Returns a resolved response dict (with 'speech_response', 'provider', 'language', etc.) or None
    if conversational AI should answer the query.
    """
    lang = speech_service.detect_language(prompt)

    # 0. Top-level Emergency Stop across ALL entry points (REST, SSE, WS)
    if security_gateway.is_emergency_stopped() and not _is_reset_estop(prompt):
        blk = intent_dispatcher.try_dispatch(prompt, camera_frame_b64=camera_frame_b64, history=history)
        return {
            "handled": True,
            "blocked": True,
            "response": (blk or {}).get("speech_response", "Blocked: Emergency Stop is active, sir."),
            "provider": "security_gateway",
            "language": lang,
        }

    # 0.5 Phase 16 Dual Identity Voice Switching (works online & offline, never auto-switches on net loss)
    try:
        from ..phase16.identity import identity_manager

        target_ident = identity_manager.detect_identity_switch(prompt)
        if target_ident:
            dec = security_gateway.check_action("identity_switch", {"identity": target_ident}, source=source)
            if not dec.allowed:
                return {
                    "handled": True,
                    "blocked": True,
                    "response": dec.reason or "Identity switch blocked by security policy.",
                    "provider": "security_gateway",
                    "language": lang,
                }
            snap = identity_manager.set_identity(target_ident, source=f"voice_{source}")
            confirm = identity_manager.get_switch_confirmation(target_ident)
            intent_dispatcher.record_assistant_reply(confirm)
            return {
                "handled": True,
                "blocked": False,
                "response": confirm,
                "provider": "phase16_identity",
                "identity_state": snap,
                "language": lang,
            }
    except Exception as exc:
        logger.debug("Phase 16 identity switch check skipped: %s", exc)

    # 0.6 Phase 17 Personal Voice ID profile commands + zero-LLM Fast Command Router
    try:
        from ..phase17.voice_id import personal_voice_id

        vid_cmd = personal_voice_id.detect_voiceid_command(prompt)
        if vid_cmd == "forget":
            dec = security_gateway.check_action("voiceid_manage", {"op": "forget"}, source=source)
            if not dec.allowed:
                return {"handled": True, "blocked": True, "response": dec.reason, "provider": "security_gateway", "language": lang}
            res = personal_voice_id.forget()
            msg = "Local voice profile removed. Everyone can wake the assistant until you register again, sir." if res.get("removed") else "No voice profile was registered, sir."
            return {"handled": True, "blocked": False, "response": msg, "provider": "phase17_voice_id", "language": lang}
        if vid_cmd == "enroll":
            return {
                "handled": True,
                "blocked": False,
                "response": "Voice ID enrollment is ready locally via /api/phase17/voiceid/enroll (record 3 short English, Telugu, or Tenglish clips; stored only on this PC, never uploaded to the cloud), sir.",
                "provider": "phase17_voice_id",
                "language": lang,
            }
        if vid_cmd == "status":
            st = personal_voice_id.get_status()
            msg = (
                f"Voice ID is {'active' if st['active'] else 'inactive'} "
                f"(enrolled={st['enrolled']}, samples={st['sample_count']}, "
                f"threshold={st['threshold']}, local-only offline model={'ready' if st['offline_ready'] else 'missing'}), sir."
            )
            return {"handled": True, "blocked": False, "response": msg, "provider": "phase17_voice_id", "language": lang}
    except Exception as exc:
        logger.debug("Phase 17 Voice ID command check skipped: %s", exc)

    try:
        from ..phase17.fast_router import fast_command_router

        fast_res = fast_command_router.try_execute(prompt, source=source)
        if fast_res and fast_res.get("handled"):
            resp_t = fast_res.get("speech_response", "Done, sir.")
            intent_dispatcher.record_assistant_reply(resp_t)
            return {
                "handled": True,
                "blocked": bool(fast_res.get("blocked")),
                "status": "fast_path",
                "response": resp_t,
                "provider": "security_gateway" if fast_res.get("blocked") else "phase17_fast_router",
                "fast_path": True,
                "confidence": fast_res.get("confidence"),
                "latency_ms": fast_res.get("latency_ms"),
                "language": speech_service.detect_language(resp_t) if resp_t else lang,
                "raw": fast_res,
            }
    except Exception as exc:
        logger.debug("Phase 17 fast command router skipped: %s", exc)

    # 1. Context-aware Pending Action Resolution (profile choice, WA contact/message with topic escape, approvals)
    if pending_action_manager.has_pending():
        resolved = pending_action_manager.resolve_pending(prompt)
        if resolved and resolved.get("handled"):
            resp_t = resolved.get("speech_response", "Done, sir.")
            return {
                "handled": True,
                "blocked": bool(resolved.get("blocked")),
                "clear_profile_ui": resolved.get("action") in ("browser_open", "browser_cancelled"),
                "status": resolved.get("status"),
                "response": resp_t,
                "provider": "security_gateway" if resolved.get("blocked") else "automation_dispatcher",
                "language": speech_service.detect_language(resp_t),
            }

    # 2. Phase 6 Autonomous Engineering Agent (with conceptual-question guard)
    eng_res = dispatch_engineering_chat(prompt)
    if eng_res and eng_res.get("handled"):
        prov = "security_gateway" if eng_res.get("blocked") else "phase6_engineering_agent"
        return {
            "handled": True,
            "blocked": bool(eng_res.get("blocked")),
            "response": eng_res.get("speech_response", "Autonomous engineering task started, sir."),
            "provider": prov,
            "language": lang,
        }

    # 3. Phase 9 Coordinator (Deep Research / Persistent Scheduler / Monitors / Briefings)
    p9_res = await asyncio.to_thread(multi_agent_coordinator.try_route_chat, prompt)
    if p9_res and p9_res.get("handled"):
        prov = "security_gateway" if p9_res.get("blocked") else "phase9_coordinator"
        return {
            "handled": True,
            "blocked": bool(p9_res.get("blocked")),
            "response": p9_res.get("speech_response", "Phase 9 workflow completed, sir."),
            "provider": prov,
            "language": lang,
        }

    # 4. Deterministic High-Precision Fast-Path
    auto_res = intent_dispatcher.try_dispatch(
        prompt,
        camera_frame_b64=camera_frame_b64,
        history=history,
    )
    if auto_res and auto_res.get("handled"):
        if auto_res.get("action") == "screen_analyze" and auto_res.get("image_b64"):
            vis_resp, vis_prov = await _resolve_vision(auto_res, prompt)
            intent_dispatcher.record_assistant_reply(vis_resp)
            return {
                "handled": True,
                "response": vis_resp,
                "provider": vis_prov,
                "language": lang,
                "raw": auto_res,
            }
        resp_t = auto_res.get("speech_response", "Directive executed successfully, sir.")
        resp_lang = speech_service.detect_language(resp_t) if resp_t else lang
        return {
            "handled": True,
            "blocked": bool(auto_res.get("blocked")),
            "status": auto_res.get("status"),
            "browser": auto_res.get("browser"),
            "profiles": auto_res.get("profiles"),
            "url": auto_res.get("url"),
            "response": resp_t,
            "provider": "security_gateway" if auto_res.get("blocked") else "automation_dispatcher",
            "language": resp_lang if resp_lang != "en" else lang,
            "raw": auto_res,
        }

    # 5. Universal Semantic Intent & Multi-Tool Dispatcher (skip slow LLM tool-probe on pure conversation!)
    if _should_skip_tool_llm_probe(prompt, camera_frame_b64, doc_ids):
        return None
    tier2_res = await intent_dispatcher.try_ai_dispatch(
        prompt,
        history=history,
        camera_frame_b64=camera_frame_b64,
        doc_ids=doc_ids,
        abort_check=abort_check,
    )
    if tier2_res and tier2_res.get("handled"):
        if tier2_res.get("blocked"):
            return {
                "handled": True,
                "blocked": True,
                "response": tier2_res.get("speech_response", "Blocked by security policy, sir."),
                "provider": "security_gateway",
                "language": lang,
            }
        if tier2_res.get("action") == "screen_analyze" and tier2_res.get("image_b64"):
            vis_resp, vis_prov = await _resolve_vision(tier2_res, prompt)
            intent_dispatcher.record_assistant_reply(vis_resp)
            return {
                "handled": True,
                "response": vis_resp,
                "provider": vis_prov,
                "language": lang,
                "raw": tier2_res,
            }
        resp_t = tier2_res.get("speech_response", "Directive executed successfully, sir.")
        intent_dispatcher.record_assistant_reply(resp_t)
        resp_lang = speech_service.detect_language(resp_t) if resp_t else lang
        return {
            "handled": True,
            "status": tier2_res.get("status"),
            "browser": tier2_res.get("browser"),
            "profiles": tier2_res.get("profiles"),
            "url": tier2_res.get("url"),
            "response": resp_t,
            "provider": tier2_res.get("via_tool_caller", "automation_tool_caller"),
            "language": resp_lang if resp_lang != "en" else lang,
            "raw": tier2_res,
        }

    return None


async def run_unified_chat_sync(
    prompt: str,
    *,
    history: List[Dict[str, str]],
    provider: str = "gemini",
    camera_frame_b64: Optional[str] = None,
    doc_ids: Optional[List[str]] = None,
    abort_check: Any = None,
    source: str = "rest_chat",
) -> Dict[str, Any]:
    """Execute unified pipeline end-to-end returning full ChatResponse dict."""
    pre = await resolve_pre_chat_stages(
        prompt,
        history=history,
        camera_frame_b64=camera_frame_b64,
        doc_ids=doc_ids,
        abort_check=abort_check,
        source=source,
    )
    if pre:
        return pre

    enriched_prompt = _build_enriched_prompt(prompt, doc_ids=doc_ids)
    # Only reuse cache when no active attached doc IDs filter was explicitly changed
    has_active_docs = bool(doc_ids or document_intelligence.list_documents(active_only=True))
    if not has_active_docs:
        cached = model_router.check_response_cache(prompt, history_len=len(history))
        if cached:
            c_resp, c_prov = cached
            intent_dispatcher.record_assistant_reply(c_resp)
            return {
                "handled": True,
                "response": c_resp,
                "provider": f"{c_prov}_cached",
                "language": speech_service.detect_language(c_resp),
            }

    pref = (provider or "gemini").lower()
    if pref != "parallel":
        route_dec = model_router.route_query(
            prompt,
            preferred_provider=("auto" if pref == "gemini" else pref),
            has_image=bool(camera_frame_b64),
            history_len=len(history),
        )
        if route_dec.selected_provider in ("gemini", "groq", "nvidia", "openrouter", "local_llama", "ollama", "offline_local"):
            pref = route_dec.selected_provider

    if pref == "parallel":
        parallel_res = await parallel_ai_service.generate_parallel_response(enriched_prompt, history)
        if parallel_res.get("success"):
            resp_txt = parallel_res["response"]
            intent_dispatcher.record_assistant_reply(resp_txt)
            memory_rag.record_turn_async(prompt, resp_txt, source=source)
            return {
                "handled": True,
                "response": resp_txt,
                "provider": f"parallel_{parallel_res['selected_provider']}",
                "language": speech_service.detect_language(resp_txt),
            }
        raise RuntimeError(parallel_res.get("selection_reason", "All AI providers failed."))

    failover_res = await ai_failover.generate_async(
        enriched_prompt,
        history=history,
        preferred_provider=pref,
        session_id=source,
    )
    if failover_res.get("success"):
        prov_tag = failover_res["provider"]
        if failover_res.get("failed_over"):
            prov_tag = f"{prov_tag}_failover"
        resp_txt = failover_res["response"]
        intent_dispatcher.record_assistant_reply(resp_txt)
        if not has_active_docs:
            model_router.store_response_cache(prompt, resp_txt, prov_tag)
        memory_rag.record_turn_async(prompt, resp_txt, source=source)
        lifecycle_manager.reclaim_memory_if_needed()
        return {
            "handled": True,
            "response": resp_txt,
            "provider": prov_tag,
            "language": speech_service.detect_language(resp_txt),
        }
    raise RuntimeError(failover_res.get("error", "All AI providers failed."))


async def stream_unified_conversational(
    prompt: str,
    *,
    history: List[Dict[str, str]],
    provider: str = "gemini",
    camera_frame_b64: Optional[str] = None,
    doc_ids: Optional[List[str]] = None,
    abort_check: Any = None,
    source: str = "rest_stream",
) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Stream grounded conversational deltas with active disconnect cancellation, Emergency Stop checks,
    Phase 8 Memory/RAG + PDF enrichment, cache, adaptive learning, and memory reclamation.
    Yields events: {"type": "delta", "delta": str} | {"type": "aborted", "reason": str} | {"type": "done", "full_text": str, "provider": str} | {"type": "error", "error": str}
    """
    start_epoch = security_gateway.stop_epoch
    enriched_prompt = _build_enriched_prompt(prompt, doc_ids=doc_ids)
    has_active_docs = bool(doc_ids or document_intelligence.list_documents(active_only=True))

    if not has_active_docs:
        cached = model_router.check_response_cache(prompt, history_len=len(history))
        if cached:
            c_resp, c_prov = cached
            intent_dispatcher.record_assistant_reply(c_resp)
            words = c_resp.split(" ")
            for i, w in enumerate(words):
                abort_reason = await _eval_abort(abort_check, start_epoch)
                if abort_reason:
                    yield {"type": "aborted", "reason": abort_reason}
                    return
                yield {"type": "delta", "delta": (" " if i > 0 else "") + w}
                await asyncio.sleep(0.004)
            yield {"type": "done", "full_text": c_resp, "provider": f"{c_prov}_cached"}
            return

    pref = (provider or "gemini").lower()
    route_dec = model_router.route_query(
        prompt,
        preferred_provider=("auto" if pref in ("gemini", "parallel") else pref),
        has_image=bool(camera_frame_b64),
        history_len=len(history),
    )
    if pref != "parallel" and route_dec.selected_provider in (
        "gemini", "groq", "nvidia", "openrouter", "local_llama", "offline_local"
    ):
        pref = route_dec.selected_provider

    if pref == "parallel":
        parallel_res = await parallel_ai_service.generate_parallel_response(enriched_prompt, history)
        if parallel_res.get("success"):
            full_text = parallel_res["response"]
            intent_dispatcher.record_assistant_reply(full_text)
            memory_rag.record_turn_async(prompt, full_text, source=source)
            for i, w in enumerate(full_text.split(" ")):
                abort_reason = await _eval_abort(abort_check, start_epoch)
                if abort_reason:
                    yield {"type": "aborted", "reason": abort_reason}
                    return
                yield {"type": "delta", "delta": (" " if i > 0 else "") + w}
                await asyncio.sleep(0.008)
            yield {"type": "done", "full_text": full_text, "provider": f"parallel_{parallel_res['selected_provider']}"}
        else:
            yield {"type": "error", "error": parallel_res.get("selection_reason", "AI generation failed.")}
        return

    streamed_parts: List[str] = []
    t0 = time.time()
    ttft_ms: Optional[float] = None
    try:
        async for delta in ai_failover.stream_with_failover(
            enriched_prompt,
            history=history,
            preferred_provider=pref,
            session_id=source,
        ):
            abort_reason = await _eval_abort(abort_check, start_epoch)
            if abort_reason:
                yield {"type": "aborted", "reason": abort_reason, "partial": "".join(streamed_parts)}
                return
            if ttft_ms is None and delta:
                ttft_ms = round((time.time() - t0) * 1000.0, 1)
            streamed_parts.append(delta)
            yield {"type": "delta", "delta": delta}

        full_streamed = "".join(streamed_parts).strip()
        total_ms = round((time.time() - t0) * 1000.0, 1)
        if full_streamed:
            intent_dispatcher.record_assistant_reply(full_streamed)
            if not has_active_docs:
                model_router.store_response_cache(prompt, full_streamed, route_dec.selected_provider)
            memory_rag.record_turn_async(prompt, full_streamed, source=source)
            try:
                from ..phase10.learning import adaptive_learning

                adaptive_learning.record_interaction_eval(
                    query=prompt,
                    response_text=full_streamed,
                    provider=route_dec.selected_provider,
                    model=route_dec.selected_model,
                    latency_sec=max(0.05, total_ms / 1000.0),
                    category=route_dec.complexity.category,
                    succeeded=True,
                )
            except Exception:
                pass
            lifecycle_manager.reclaim_memory_if_needed()
        yield {
            "type": "done",
            "full_text": full_streamed,
            "provider": route_dec.selected_provider,
            "model": route_dec.selected_model,
            "ttft_ms": ttft_ms,
            "total_ms": total_ms,
        }
    except Exception as exc:
        yield {"type": "error", "error": str(exc)}
