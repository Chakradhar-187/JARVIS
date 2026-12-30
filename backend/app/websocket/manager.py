import json
import base64
import logging
import asyncio
import re
import time
from typing import Set, Dict, Any, Optional
from fastapi import WebSocket, WebSocketDisconnect
from ..services.gemini_service import gemini_service
from ..services.groq_service import groq_service
from ..services.parallel_ai_service import parallel_ai_service
from ..services.ai_failover import ai_failover
from ..services.speech_service import speech_service
from ..services.fish_audio_service import fish_audio_service
from ..automation.intent_dispatcher import intent_dispatcher
from ..automation.pending_actions import pending_action_manager
from ..phase6.agent_engine import dev_manager
from ..phase6.intent_router import dispatch_engineering_chat
from ..phase8.memory_rag import memory_rag
from ..phase9.coordinator import multi_agent_coordinator
from ..phase9.proactive import proactive_assistant
from ..phase9.scheduler import persistent_scheduler
from ..phase13.audio_stream import streaming_audio_manager
from ..phase13.change_observer import screen_change_observer
from ..phase13.interruption import detect_interruption_intent, global_escape_hook
from ..phase13.speculative_planner import speculative_planner
from ..security.gateway import security_gateway
from ..config import settings

logger = logging.getLogger("jarvis.ws")


def _collect_connect_statuses() -> Dict[str, Any]:
    """Gather optional Phase 6-13 status snapshots in a worker thread so WS connect never stalls."""
    out: Dict[str, Any] = {
        "pending_approvals": security_gateway.list_pending_approvals(),
        "active_dev_task": dev_manager.get_status().get("active_task"),
    }
    try:
        from ..phase7.mcp_client import mcp_manager
        out["phase7_status"] = mcp_manager.get_hud_state()
    except Exception:
        pass
    try:
        out["phase9_status"] = multi_agent_coordinator.get_hud_state()
    except Exception:
        pass
    try:
        from ..phase10.router import model_router
        from ..phase10.offline import offline_intelligence
        from ..phase10.lifecycle import lifecycle_manager
        out["phase10_status"] = {
            "router": model_router.get_status(),
            "offline": offline_intelligence.get_status(),
            "lifecycle": lifecycle_manager.get_status(),
        }
    except Exception:
        pass
    try:
        from ..phase11.local_llm import local_llm_engine
        from ..phase11.browser_agent import browser_agent
        from ..phase11.computer_agent import computer_agent
        out["phase11_status"] = {
            "local_llm": local_llm_engine.get_status(),
            "browser_agent": browser_agent.get_status(),
            "computer_agent": computer_agent.get_status(),
        }
    except Exception:
        pass
    try:
        out["phase13_status"] = {
            "streaming": streaming_audio_manager.get_status(),
            "keyboard_hook": global_escape_hook.get_status(),
            "screen_observer": screen_change_observer.get_status(),
        }
    except Exception:
        pass
    try:
        from ..phase15.modes import execution_mode_manager
        out["phase15_mode"] = execution_mode_manager.get_status()
    except Exception:
        pass
    try:
        from ..phase16.connectivity import connectivity_monitor
        from ..phase16.desktop_orb import orb_manager
        from ..phase16.identity import identity_manager
        conn_stat = connectivity_monitor.get_status()
        out["phase16_state"] = {
            **identity_manager.get_status(internet_online=conn_stat["internet_online"]),
            "connectivity": conn_stat,
            "orb_running": orb_manager.is_running(),
        }
    except Exception:
        pass
    return out


class WebSocketManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()
        self.speech_cancelled: Dict[WebSocket, bool] = {}
        self.active_chat_tasks: Dict[WebSocket, asyncio.Task] = {}
        self.session_busy: Dict[WebSocket, bool] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        security_gateway.register_cancel_hook("websocket_sessions", self.cancel_all_active)
        persistent_scheduler.set_event_broadcaster(self._emit_phase9_threadsafe)
        proactive_assistant.set_broadcaster(self._emit_phase9_threadsafe)
        try:
            from ..phase16.connectivity import connectivity_monitor
            from ..phase16.identity import identity_manager

            identity_manager.register_listener(self._emit_phase9_threadsafe)
            connectivity_monitor.register_listener(self._emit_phase9_threadsafe)
        except Exception:
            pass

    def _emit_phase9_threadsafe(self, message: Dict[str, Any]) -> None:
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop and running_loop.is_running():
                running_loop.create_task(self.broadcast_json(message))
            elif self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self.broadcast_json(message), self._loop)
        except Exception as exc:
            logger.debug(f"Phase 9 WS broadcast skipped: {exc}")

    def _cancel_socket_turn(self, websocket: WebSocket) -> bool:
        self.speech_cancelled[websocket] = True
        self.session_busy[websocket] = False
        task = self.active_chat_tasks.pop(websocket, None)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    def cancel_all_active(self, reason: str = "emergency_stop") -> int:
        count = 0
        for ws in list(self.active_connections):
            self._cancel_socket_turn(ws)
            count += 1
            if reason != "emergency_stop":
                self._emit_phase9_threadsafe({"type": "speech_interrupted", "reason": reason})
        if reason != "emergency_stop":
            logger.info("Interrupted %d active WebSocket session(s) (%s).", count, reason)
        return count

    async def broadcast_json(self, message: Dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.active_connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    async def connect(self, websocket: WebSocket) -> bool:
        client_host = websocket.client.host if websocket.client else ""
        origin = websocket.headers.get("origin")
        is_testclient = client_host == "testclient"
        authorized_origin = security_gateway.is_authorized_ws_origin(origin)
        if not is_testclient and not authorized_origin:
            try:
                await websocket.close(code=1008)
            except Exception:
                pass
            logger.warning(f"Rejected WebSocket from unauthorized origin={origin!r} host={client_host!r}")
            return False

        await websocket.accept()
        self.active_connections.add(websocket)
        self.speech_cancelled[websocket] = False
        self.session_busy[websocket] = False
        try:
            self._loop = asyncio.get_running_loop()
            security_gateway.register_ws_broadcaster(
                self.broadcast_json, self._loop
            )
        except Exception:
            pass
        logger.info(f"WebSocket client connected. Active connections: {len(self.active_connections)}")

        # Collect status snapshots off the event loop while preserving single-frame contract for clients/tests
        statuses = await asyncio.to_thread(_collect_connect_statuses)
        conn_payload: Dict[str, Any] = {
            "type": "connection",
            "status": "connected",
            "services": {
                "gemini": gemini_service.is_available,
                "groq": groq_service.is_available,
                "fish_audio": fish_audio_service.is_available,
                "automation": True,
                "voice_id": settings.FISH_VOICE_ID,
            },
            "emergency_stop_active": security_gateway.is_emergency_stopped(),
            **statuses,
        }
        if is_testclient or authorized_origin:
            conn_payload["control_token"] = security_gateway.http_control_token
        await websocket.send_json(conn_payload)
        return True

    def disconnect(self, websocket: WebSocket):
        self._cancel_socket_turn(websocket)
        self.active_connections.discard(websocket)
        self.speech_cancelled.pop(websocket, None)
        self.session_busy.pop(websocket, None)
        streaming_audio_manager.drop(f"ws_{id(websocket)}")
        logger.info(f"WebSocket client disconnected. Remaining: {len(self.active_connections)}")

    def _is_busy(self, websocket: WebSocket) -> bool:
        task = self.active_chat_tasks.get(websocket)
        return bool(self.session_busy.get(websocket, False) or (task is not None and not task.done()))

    async def _send_safe(self, websocket: WebSocket, message: Dict[str, Any]) -> None:
        try:
            await websocket.send_json(message)
        except Exception:
            pass

    async def _handle_interruption(self, websocket: WebSocket, *, reason: str = "user_interrupt", kind: str = "speech_stop") -> None:
        cancelled_task = self._cancel_socket_turn(websocket)
        with speculative_planner.metrics._lock:
            speculative_planner.metrics.interruptions_handled += 1
        if kind == "task_cancel":
            try:
                await asyncio.to_thread(dev_manager.cancel_active_task, None)
            except Exception:
                pass
        await self._send_safe(websocket, {
            "type": "speech_interrupted",
            "reason": reason,
            "kind": kind,
            "cancelled_active_task": cancelled_task,
        })

    async def handle_message(self, websocket: WebSocket, data: str):
        sid = f"ws_{id(websocket)}"
        try:
            raw_msg = json.loads(data)
            msg_type = raw_msg.get("type", "")
            payload = raw_msg.get("payload") if isinstance(raw_msg.get("payload"), dict) else raw_msg

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                try:
                    await asyncio.to_thread(proactive_assistant.flush_pending_voice_queue, synthesize_audio=False)
                except Exception:
                    pass

            elif msg_type in ("stop_speech", "interrupt"):
                reason = str(payload.get("reason") or ("voice_barge_in" if msg_type == "interrupt" else "stop_speech"))
                kind = str(payload.get("kind") or "speech_stop")
                logger.info("Interruption signal received (%s / %s).", msg_type, reason)
                await self._handle_interruption(websocket, reason=reason, kind=kind)

            elif msg_type == "approval_decision":
                approval_id = str(payload.get("id") or payload.get("approval_id") or "").strip()
                decision = str(payload.get("decision") or "").strip()
                always = bool(payload.get("always", False))
                self.speech_cancelled[websocket] = False
                res = await asyncio.to_thread(
                    security_gateway.decide_and_execute,
                    approval_id,
                    decision,
                    always=always,
                    source="websocket_hud",
                )
                pending_action_manager.clear_if_approval(approval_id)
                speech = res.get("speech_response", "")
                if speech:
                    await websocket.send_json({"type": "stream_start"})
                    await websocket.send_json({"type": "stream_delta", "delta": speech})
                    await websocket.send_json({"type": "stream_end", "full_text": speech})
                    if not security_gateway.is_emergency_stopped():
                        await self._send_tts_audio(websocket, speech)

            elif msg_type == "select_profile":
                query = payload.get("query") or payload.get("name") or str(payload.get("index", ""))
                self.speech_cancelled[websocket] = False
                await websocket.send_json({"type": "stream_start"})
                resolved = pending_action_manager.resolve_pending(query)
                if resolved and resolved.get("handled"):
                    full_response = resolved.get("speech_response", "Profile selected, sir.")
                    await websocket.send_json({"type": "profile_selection_cleared"})
                    await websocket.send_json({"type": "stream_delta", "delta": full_response})
                    await websocket.send_json({"type": "stream_end", "full_text": full_response})
                    await self._send_tts_audio(websocket, full_response)
                else:
                    err_msg = "Could not resolve selected profile, sir."
                    await websocket.send_json({"type": "stream_delta", "delta": err_msg})
                    await websocket.send_json({"type": "stream_end", "full_text": err_msg})

            elif msg_type == "cancel_dev_task":
                tid = payload.get("task_id") if isinstance(payload, dict) else None
                res = await asyncio.to_thread(dev_manager.cancel_active_task, tid)
                await websocket.send_json({"type": "dev_task_cancelled", "payload": res})

            elif msg_type == "speech_state":
                busy = bool(payload.get("speech_busy", False))
                self.session_busy[websocket] = busy
                await asyncio.to_thread(proactive_assistant.set_speech_busy, busy)

            elif msg_type == "set_identity":
                from ..phase16.identity import identity_manager
                target = str(payload.get("identity") or "").strip().lower()
                decision = security_gateway.check_action("identity_switch", {"identity": target}, source="websocket_hud")
                if not decision.allowed:
                    await self._send_safe(websocket, {"type": "error", "message": decision.reason})
                else:
                    snap = identity_manager.set_identity(target, source="websocket_hud")
                    await self._send_safe(websocket, {"type": "identity_state", **snap})

            elif msg_type == "set_orb_phase":
                from ..phase16.identity import identity_manager
                ph = str(payload.get("phase") or "idle").strip().lower()
                identity_manager.set_orb_phase(ph)

            elif msg_type == "chat":
                text = str(payload.get("text", "")).strip()
                history = payload.get("history", [])
                cam_frame = payload.get("camera_frame_b64")
                doc_ids = payload.get("doc_ids")
                if not text:
                    return
                intr = detect_interruption_intent(text, is_busy=self._is_busy(websocket))
                if intr["is_interruption"] and self._is_busy(websocket):
                    await self._handle_interruption(websocket, reason=intr["reason"], kind=intr["kind"])
                    return
                self._start_chat_task(websocket, text, history, camera_frame_b64=cam_frame, doc_ids=doc_ids)

            elif msg_type == "audio_stream_start":
                if security_gateway.is_emergency_stopped():
                    await self._send_safe(websocket, {
                        "type": "audio_stream_error",
                        "error": "Blocked: Emergency Stop is active, sir.",
                    })
                    return
                utt_id = payload.get("utterance_id")
                lang = str(payload.get("language") or "auto")
                mode = str(payload.get("mode") or "ptt")
                sess = streaming_audio_manager.start_utterance(sid, utterance_id=utt_id, language=lang, mode=mode)
                await self._send_safe(websocket, {
                    "type": "audio_stream_ready",
                    "utterance_id": sess.utterance_id,
                    "language": sess.language,
                    "mode": sess.mode,
                    "sample_rate": sess.sample_rate,
                })

            elif msg_type == "audio_stream_chunk":
                if security_gateway.is_emergency_stopped():
                    return
                pcm_b64 = payload.get("pcm16_b64")
                audio_b64 = payload.get("audio_b64")
                sr = int(payload.get("sample_rate") or 16000)
                lang = payload.get("language")
                auto_respond = bool(payload.get("auto_respond", True))
                history = payload.get("history", [])
                doc_ids = payload.get("doc_ids")
                pcm_bytes = base64.b64decode(pcm_b64) if pcm_b64 else None
                cont_bytes = base64.b64decode(audio_b64) if audio_b64 else None

                res = await streaming_audio_manager.process_chunk(
                    sid,
                    pcm16_bytes=pcm_bytes,
                    container_bytes=cont_bytes,
                    mime_type=str(payload.get("mime_type") or "audio/webm"),
                    sample_rate=sr,
                    language=lang,
                    is_busy=self._is_busy(websocket),
                )
                partial = res.get("partial")
                if partial:
                    await self._send_safe(websocket, {"type": "stt_partial", **partial})
                    plan = partial.get("speculative_plan") or {}
                    if plan.get("is_interruption") and self._is_busy(websocket):
                        await self._handle_interruption(
                            websocket,
                            reason=f"early_voice_{plan.get('interruption_kind', 'speech_stop')}",
                            kind=str(plan.get("interruption_kind") or "speech_stop"),
                        )
                        streaming_audio_manager.drop(sid)
                        return

                if res.get("auto_finalize"):
                    await self._finalize_and_dispatch_stream(
                        websocket,
                        sid,
                        auto_respond=auto_respond,
                        history=history,
                        doc_ids=doc_ids,
                        auto_finalized=True,
                    )

            elif msg_type == "audio_stream_end":
                auto_respond = bool(payload.get("auto_respond", True))
                history = payload.get("history", [])
                doc_ids = payload.get("doc_ids")
                override_text = payload.get("commit_text")
                await self._finalize_and_dispatch_stream(
                    websocket,
                    sid,
                    auto_respond=auto_respond,
                    history=history,
                    doc_ids=doc_ids,
                    override_text=override_text,
                    auto_finalized=False,
                )

            elif msg_type == "audio_stream_cancel":
                streaming_audio_manager.drop(sid)
                await self._send_safe(websocket, {"type": "audio_stream_cancelled"})

            elif msg_type == "speech_audio":
                b64_audio = payload.get("audio", "")
                mime_type = payload.get("mime_type", "audio/webm")
                auto_respond = payload.get("auto_respond", True)
                history = payload.get("history", [])
                language = payload.get("language", "auto")
                utt_id = str(payload.get("utterance_id") or "")
                doc_ids = payload.get("doc_ids")

                if b64_audio:
                    self.speech_cancelled[websocket] = False
                    await self._process_speech_input(
                        websocket, b64_audio, mime_type, auto_respond, history,
                        language=language, utterance_id=utt_id, doc_ids=doc_ids,
                    )

            else:
                logger.warning(f"Unknown message type: {msg_type}")

        except Exception as e:
            logger.error(f"Error handling WebSocket message: {e}")
            await self._send_safe(websocket, {"type": "error", "message": str(e)})

    async def _finalize_and_dispatch_stream(
        self,
        websocket: WebSocket,
        sid: str,
        *,
        auto_respond: bool,
        history: list,
        doc_ids: Optional[list] = None,
        override_text: Optional[str] = None,
        auto_finalized: bool = False,
    ) -> None:
        fin = await streaming_audio_manager.finalize_utterance(
            sid,
            is_busy=self._is_busy(websocket),
            override_text=override_text,
            auto_finalized=auto_finalized,
        )
        if not fin.get("success"):
            if not fin.get("already_finalized"):
                await self._send_safe(websocket, {
                    "type": "stt_result",
                    "utterance_id": fin.get("utterance_id", ""),
                    "text": "",
                    "language": "en",
                    "error": fin.get("error", "No speech detected."),
                })
            return

        utt_id = str(fin["utterance_id"])
        txt = str(fin["text"])
        lang = str(fin.get("language") or "en")
        stt_ms = float(fin.get("stt_ms") or 0.0)
        plan = fin.get("speculative_plan") or {}

        allowed, dedup_reason = speculative_planner.dedup.claim(utt_id, txt)
        if not allowed:
            logger.info("Duplicate utterance suppressed (%s): %s", dedup_reason, utt_id)
            await self._send_safe(websocket, {
                "type": "stt_duplicate_skipped",
                "utterance_id": utt_id,
                "reason": dedup_reason,
            })
            return

        await self._send_safe(websocket, {
            "type": "stt_final",
            "utterance_id": utt_id,
            "text": txt,
            "language": lang,
            "provider": fin.get("provider", ""),
            "stt_ms": stt_ms,
            "reused_early_transcript": bool(fin.get("reused_early_transcript")),
            "auto_finalized": bool(fin.get("auto_finalized")),
            "speculative_plan": plan,
        })

        # Keep backward-compatible stt_result event
        await self._send_safe(websocket, {
            "type": "stt_result",
            "utterance_id": utt_id,
            "text": txt,
            "language": lang,
        })

        if plan.get("is_interruption"):
            await self._handle_interruption(
                websocket,
                reason=f"voice_{plan.get('interruption_kind', 'speech_stop')}",
                kind=str(plan.get("interruption_kind") or "speech_stop"),
            )
            return

        if auto_respond and not self.speech_cancelled.get(websocket, False):
            self._start_chat_task(
                websocket,
                txt,
                history,
                doc_ids=doc_ids,
                stt_ms=stt_ms,
                speculative_hit=bool(fin.get("reused_early_transcript")),
            )

    def _start_chat_task(
        self,
        websocket: WebSocket,
        text: str,
        history: list,
        *,
        camera_frame_b64: Optional[str] = None,
        doc_ids: Optional[list] = None,
        stt_ms: float = 0.0,
        speculative_hit: bool = False,
    ) -> None:
        # Cancel any still-running turn cleanly before launching the new turn
        prev = self.active_chat_tasks.pop(websocket, None)
        if prev is not None and not prev.done():
            prev.cancel()
        self.speech_cancelled[websocket] = False
        task = asyncio.create_task(
            self._run_chat_task(
                websocket, text, history,
                camera_frame_b64=camera_frame_b64,
                doc_ids=doc_ids,
                stt_ms=stt_ms,
                speculative_hit=speculative_hit,
            )
        )
        self.active_chat_tasks[websocket] = task

    async def _run_chat_task(
        self,
        websocket: WebSocket,
        text: str,
        history: list,
        *,
        camera_frame_b64: Optional[str] = None,
        doc_ids: Optional[list] = None,
        stt_ms: float = 0.0,
        speculative_hit: bool = False,
    ) -> None:
        try:
            await self._process_chat(
                websocket, text, history,
                camera_frame_b64=camera_frame_b64,
                doc_ids=doc_ids,
                stt_ms=stt_ms,
                speculative_hit=speculative_hit,
            )
        except asyncio.CancelledError:
            logger.info("Active WebSocket chat task cancelled cleanly.")
            await self._send_safe(websocket, {"type": "speech_interrupted", "reason": "task_cancelled"})
        finally:
            cur = self.active_chat_tasks.get(websocket)
            if cur is asyncio.current_task():
                self.active_chat_tasks.pop(websocket, None)

    async def _send_tts_audio(self, websocket: WebSocket, text: str, *, purpose: str = "response"):
        if not text or self.speech_cancelled.get(websocket, False):
            return
        from ..phase16.voice_engine import dual_voice_engine

        try:
            res = await dual_voice_engine.synthesize(text, purpose=purpose)
            if not self.speech_cancelled.get(websocket, False) and res.audio_bytes:
                b64_audio = base64.b64encode(res.audio_bytes).decode("utf-8")
                await self._send_safe(websocket, {
                    "type": "audio_ready",
                    "audio": b64_audio,
                    "format": res.fmt,
                    "text": text,
                    "provider": res.provider,
                    "voice": res.voice,
                    "identity": res.identity,
                    "purpose": res.purpose,
                    "online": res.online,
                    "deduped": res.deduped,
                })
        except Exception as e:
            logger.warning(f"Phase 16 unified TTS synthesis error: {e}")

    async def _process_chat(
        self,
        websocket: WebSocket,
        text: str,
        history: list,
        camera_frame_b64: Optional[str] = None,
        doc_ids: Optional[list] = None,
        stt_ms: float = 0.0,
        speculative_hit: bool = False,
    ):
        await self._send_safe(websocket, {"type": "stream_start"})
        self.session_busy[websocket] = True
        proactive_assistant.set_speech_busy(True)
        try:
            await self._process_chat_inner(
                websocket, text, history,
                camera_frame_b64=camera_frame_b64,
                doc_ids=doc_ids,
                stt_ms=stt_ms,
                speculative_hit=speculative_hit,
            )
        finally:
            self.session_busy[websocket] = False
            await asyncio.to_thread(proactive_assistant.set_speech_busy, False)

    async def _process_chat_inner(
        self,
        websocket: WebSocket,
        text: str,
        history: list,
        camera_frame_b64: Optional[str] = None,
        doc_ids: Optional[list] = None,
        stt_ms: float = 0.0,
        speculative_hit: bool = False,
    ):
        from ..phase12.unified_pipeline import resolve_pre_chat_stages, stream_unified_conversational

        t_act_start = time.perf_counter()

        def _ws_abort() -> bool:
            return bool(self.speech_cancelled.get(websocket, False))

        pre = await resolve_pre_chat_stages(
            text,
            history=history or [],
            camera_frame_b64=camera_frame_b64,
            doc_ids=doc_ids,
            abort_check=_ws_abort,
            source=f"ws_{id(websocket)}",
        )
        if _ws_abort():
            await self._send_safe(websocket, {"type": "stream_end", "full_text": ""})
            return

        if pre and pre.get("handled"):
            action_ms = (time.perf_counter() - t_act_start) * 1000.0
            speculative_planner.metrics.record_turn(
                stt_ms=stt_ms,
                action_ms=action_ms,
                total_ms=stt_ms + action_ms,
                speculative_hit=speculative_hit,
            )
            if pre.get("clear_profile_ui"):
                await self._send_safe(websocket, {"type": "profile_selection_cleared"})
            if pre.get("status") == "AWAITING_PROFILE_SELECTION":
                await self._send_safe(websocket, {
                    "type": "profile_selection_required",
                    "browser": pre.get("browser", "Google Chrome"),
                    "profiles": pre.get("profiles", []),
                    "url": pre.get("url"),
                })
            full_response = pre.get("response", "Directive executed successfully, sir.")
            await self._send_safe(websocket, {"type": "stream_delta", "delta": full_response})
            await self._send_safe(websocket, {"type": "stream_end", "full_text": full_response})
            await self._send_tts_audio(websocket, full_response)
            return

        collected: list[str] = []
        full_response = ""
        sent_buf = ""
        sent_seq = 0
        tts_tasks: list[asyncio.Task] = []
        sent_end_re = re.compile(r"([.!?][\"')\]]?\s+)|(\n\n)")

        def _queue_sentence_tts(s_txt: str) -> None:
            nonlocal sent_seq
            clean_s = s_txt.strip()
            if not clean_s or _ws_abort():
                return
            sent_seq += 1
            prev_task = tts_tasks[-1] if tts_tasks else None
            seq_num = sent_seq

            async def _synth_and_emit(prev: Optional[asyncio.Task], txt_chunk: str, seq_id: int) -> None:
                from ..phase16.voice_engine import dual_voice_engine
                try:
                    # Synthesize in parallel right away, emit strictly in order!
                    res = await dual_voice_engine.synthesize(txt_chunk, purpose="response")
                    if prev is not None:
                        try:
                            await prev
                        except Exception:
                            pass
                    if not _ws_abort() and res.audio_bytes:
                        b64_audio = base64.b64encode(res.audio_bytes).decode("utf-8")
                        await self._send_safe(websocket, {
                            "type": "audio_ready",
                            "audio": b64_audio,
                            "format": res.fmt,
                            "text": txt_chunk,
                            "seq": seq_id,
                            "provider": res.provider,
                            "voice": res.voice,
                            "identity": res.identity,
                            "purpose": res.purpose,
                            "online": res.online,
                            "deduped": res.deduped,
                        })
                except Exception as exc:
                    logger.warning("WS sentence TTS error (seq=%d): %s", seq_id, exc)

            tts_tasks.append(asyncio.create_task(_synth_and_emit(prev_task, clean_s, seq_num)))

        async for ev in stream_unified_conversational(
            text,
            history=history or [],
            provider="auto",
            camera_frame_b64=camera_frame_b64,
            doc_ids=doc_ids,
            abort_check=_ws_abort,
            source=f"ws_{id(websocket)}",
        ):
            etype = ev.get("type")
            if etype == "delta":
                d = ev["delta"]
                collected.append(d)
                sent_buf += d
                await self._send_safe(websocket, {"type": "stream_delta", "delta": d})
                while True:
                    m = sent_end_re.search(sent_buf)
                    if not m:
                        break
                    cut = m.end()
                    _queue_sentence_tts(sent_buf[:cut])
                    sent_buf = sent_buf[cut:]
            elif etype == "aborted":
                for t in tts_tasks:
                    t.cancel()
                logger.info("WebSocket chat stream aborted cleanly (%s).", ev.get("reason"))
                await self._send_safe(websocket, {"type": "stream_end", "full_text": "".join(collected)})
                return
            elif etype == "done":
                full_response = (ev.get("full_text") or "".join(collected)).strip()
            elif etype == "error":
                logger.error(f"WebSocket unified stream failed: {ev.get('error')}")
                full_response = ""

        action_ms = (time.perf_counter() - t_act_start) * 1000.0
        speculative_planner.metrics.record_turn(
            stt_ms=stt_ms,
            action_ms=action_ms,
            total_ms=stt_ms + action_ms,
            speculative_hit=speculative_hit,
        )

        if not full_response:
            full_response = "I apologize, sir, I did not catch a response from the AI service."
            await self._send_safe(websocket, {"type": "stream_delta", "delta": full_response})
            _queue_sentence_tts(full_response)
        elif sent_buf.strip():
            _queue_sentence_tts(sent_buf)

        await self._send_safe(websocket, {"type": "stream_end", "full_text": full_response, "stt_ms": round(stt_ms, 1)})
        if tts_tasks:
            try:
                await asyncio.gather(*tts_tasks, return_exceptions=True)
            except Exception:
                pass

    async def _process_speech_input(
        self,
        websocket: WebSocket,
        b64_audio: str,
        mime_type: str,
        auto_respond: bool,
        history: list,
        language: str = "auto",
        utterance_id: str = "",
        doc_ids: Optional[list] = None,
    ):
        try:
            audio_bytes = base64.b64decode(b64_audio)
            await self._send_safe(websocket, {"type": "stt_processing"})

            t0 = time.perf_counter()
            result = await speech_service.transcribe_audio(
                audio_bytes, mime_type, language=language, prefer_fast_stt=True,
            )
            stt_ms = (time.perf_counter() - t0) * 1000.0
            transcript = result.get("text", "").strip()
            detected_lang = result.get("language", "en")

            if not transcript:
                await self._send_safe(websocket, {
                    "type": "stt_result",
                    "text": "",
                    "language": detected_lang,
                    "error": "No speech detected.",
                })
                return

            if utterance_id:
                allowed, reason = speculative_planner.dedup.claim(utterance_id, transcript)
                if not allowed:
                    await self._send_safe(websocket, {
                        "type": "stt_duplicate_skipped",
                        "utterance_id": utterance_id,
                        "reason": reason,
                    })
                    return

            await self._send_safe(websocket, {
                "type": "stt_result",
                "utterance_id": utterance_id,
                "text": transcript,
                "language": detected_lang,
                "provider": result.get("provider", ""),
                "stt_ms": round(stt_ms, 1),
            })

            intr = detect_interruption_intent(transcript, is_busy=self._is_busy(websocket))
            if intr["is_interruption"]:
                await self._handle_interruption(websocket, reason=intr["reason"], kind=intr["kind"])
                return

            if auto_respond and not self.speech_cancelled.get(websocket, False):
                self._start_chat_task(websocket, transcript, history, doc_ids=doc_ids, stt_ms=stt_ms)

        except Exception as e:
            logger.error(f"Speech processing error: {e}")
            await self._send_safe(websocket, {"type": "error", "message": f"Speech transcription error: {e}"})


manager = WebSocketManager()
