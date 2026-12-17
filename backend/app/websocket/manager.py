import json
import base64
import logging
import asyncio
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
from ..security.gateway import security_gateway
from ..config import settings

logger = logging.getLogger("jarvis.ws")

class WebSocketManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()
        self.speech_cancelled: Dict[WebSocket, bool] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        security_gateway.register_cancel_hook("websocket_sessions", self.cancel_all_active)
        persistent_scheduler.set_event_broadcaster(self._emit_phase9_threadsafe)
        proactive_assistant.set_broadcaster(self._emit_phase9_threadsafe)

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

    def cancel_all_active(self) -> None:
        for ws in list(self.active_connections):
            self.speech_cancelled[ws] = True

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
        try:
            self._loop = asyncio.get_running_loop()
            security_gateway.register_ws_broadcaster(
                self.broadcast_json, self._loop
            )
        except Exception:
            pass
        logger.info(f"WebSocket client connected. Active connections: {len(self.active_connections)}")
        
        # Send initial status payload (control_token only sent to authorized UI origins)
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
            "pending_approvals": security_gateway.list_pending_approvals(),
            "active_dev_task": dev_manager.get_status().get("active_task"),
        }
        try:
            from ..phase7.mcp_client import mcp_manager
            conn_payload["phase7_status"] = mcp_manager.get_hud_state()
        except Exception:
            pass
        try:
            conn_payload["phase9_status"] = multi_agent_coordinator.get_hud_state()
        except Exception:
            pass
        try:
            from ..phase10.router import model_router
            from ..phase10.offline import offline_intelligence
            from ..phase10.lifecycle import lifecycle_manager
            conn_payload["phase10_status"] = {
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
            conn_payload["phase11_status"] = {
                "local_llm": local_llm_engine.get_status(),
                "browser_agent": browser_agent.get_status(),
                "computer_agent": computer_agent.get_status(),
            }
        except Exception:
            pass
        if is_testclient or authorized_origin:
            conn_payload["control_token"] = security_gateway.http_control_token
        await websocket.send_json(conn_payload)
        return True

    def disconnect(self, websocket: WebSocket):
        self.active_connections.discard(websocket)
        self.speech_cancelled.pop(websocket, None)
        logger.info(f"WebSocket client disconnected. Remaining: {len(self.active_connections)}")

    async def handle_message(self, websocket: WebSocket, data: str):
        try:
            raw_msg = json.loads(data)
            msg_type = raw_msg.get("type", "")
            # Support BOTH SocketClient `{type, payload}` contract AND flat payloads
            payload = raw_msg.get("payload") if isinstance(raw_msg.get("payload"), dict) else raw_msg

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                try:
                    await asyncio.to_thread(proactive_assistant.flush_pending_voice_queue, synthesize_audio=False)
                except Exception:
                    pass

            elif msg_type == "stop_speech":
                # User pressed ABORT or spoke over assistant
                logger.info("Voice interruption signal received (ABORT).")
                self.speech_cancelled[websocket] = True
                await websocket.send_json({"type": "speech_interrupted"})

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
                await asyncio.to_thread(proactive_assistant.set_speech_busy, busy)

            elif msg_type == "chat":
                text = payload.get("text", "").strip()
                history = payload.get("history", [])
                cam_frame = payload.get("camera_frame_b64")
                if not text:
                    return
                self.speech_cancelled[websocket] = False
                await self._process_chat(websocket, text, history, camera_frame_b64=cam_frame)

            elif msg_type == "speech_audio":
                # Raw microphone audio from frontend
                b64_audio = payload.get("audio", "")
                mime_type = payload.get("mime_type", "audio/webm")
                auto_respond = payload.get("auto_respond", True)
                history = payload.get("history", [])
                
                if b64_audio:
                    self.speech_cancelled[websocket] = False
                    await self._process_speech_input(websocket, b64_audio, mime_type, auto_respond, history)

            else:
                logger.warning(f"Unknown message type: {msg_type}")

        except Exception as e:
            logger.error(f"Error handling WebSocket message: {e}")
            await websocket.send_json({"type": "error", "message": str(e)})

    async def _send_tts_audio(self, websocket: WebSocket, text: str):
        if not text or self.speech_cancelled.get(websocket, False):
            return
        from ..phase11.local_llm import local_llm_engine

        if fish_audio_service.is_available and not local_llm_engine.is_effectively_offline():
            try:
                audio_bytes = await fish_audio_service.generate_speech(text)
                if not self.speech_cancelled.get(websocket, False) and audio_bytes:
                    b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
                    await websocket.send_json({
                        "type": "audio_ready",
                        "audio": b64_audio,
                        "format": "mp3",
                        "text": text,
                    })
                    return
            except Exception as e:
                logger.warning(f"Fish Audio synthesis error: {e}")

        # Secondary offline fallback: Windows SAPI5 WAV (only if Fish Audio unavailable/failed)
        try:
            from ..phase10.offline import offline_intelligence

            wav_bytes = await asyncio.to_thread(offline_intelligence.synthesize_offline_tts_wav, text)
            if not self.speech_cancelled.get(websocket, False) and wav_bytes:
                b64_wav = base64.b64encode(wav_bytes).decode("utf-8")
                await websocket.send_json({
                    "type": "audio_ready",
                    "audio": b64_wav,
                    "format": "wav",
                    "text": text,
                })
        except Exception as e2:
            logger.debug(f"Offline SAPI5 TTS fallback skipped: {e2}")

    async def _process_chat(self, websocket: WebSocket, text: str, history: list, camera_frame_b64: Optional[str] = None):
        await websocket.send_json({"type": "stream_start"})
        proactive_assistant.set_speech_busy(True)
        full_response = ""
        try:
            await self._process_chat_inner(websocket, text, history, camera_frame_b64=camera_frame_b64)
        finally:
            await asyncio.to_thread(proactive_assistant.set_speech_busy, False)

    async def _process_chat_inner(self, websocket: WebSocket, text: str, history: list, camera_frame_b64: Optional[str] = None):
        full_response = ""

        # 1. Check if there is an active pending action awaiting profile disambiguation
        if pending_action_manager.has_pending():
            resolved = pending_action_manager.resolve_pending(text)
            if resolved and resolved.get("handled"):
                full_response = resolved.get("speech_response", "Profile selected, sir.")
                await websocket.send_json({"type": "profile_selection_cleared"})
                await websocket.send_json({"type": "stream_delta", "delta": full_response})
                await websocket.send_json({"type": "stream_end", "full_text": full_response})
                await self._send_tts_audio(websocket, full_response)
                return

        # 2. Check Phase 6 Autonomous Engineering Engine -> Phase 9 Coordinator -> Tier 1 -> Tier 2
        auto_res = dispatch_engineering_chat(text)
        if not auto_res or not auto_res.get("handled"):
            auto_res = await asyncio.to_thread(multi_agent_coordinator.try_route_chat, text)
        if not auto_res or not auto_res.get("handled"):
            auto_res = intent_dispatcher.try_dispatch(
                text,
                camera_frame_b64=camera_frame_b64,
                history=history,
            )
        if not auto_res or not auto_res.get("handled"):
            # Tier 2: Iron Man native function/tool calling (Gemini types.Tool -> Groq OpenAI tools)
            auto_res = await intent_dispatcher.try_ai_dispatch(
                text,
                history=history,
                camera_frame_b64=camera_frame_b64,
            )

        if auto_res and auto_res.get("handled"):
            # Check if directive resulted in pending profile selection requirement
            if auto_res.get("status") == "AWAITING_PROFILE_SELECTION":
                await websocket.send_json({
                    "type": "profile_selection_required",
                    "browser": auto_res.get("browser", "Google Chrome"),
                    "profiles": auto_res.get("profiles", []),
                    "url": auto_res.get("url"),
                })

            if auto_res.get("action") == "screen_analyze" and auto_res.get("image_b64"):
                from ..phase11.local_llm import local_llm_engine

                if local_llm_engine.is_effectively_offline():
                    full_response = await asyncio.to_thread(
                        local_llm_engine.describe_screen_offline,
                        auto_res.get("prompt", text),
                        auto_res["image_b64"],
                        auto_res.get("active_window") or "",
                    )
                else:
                    full_response = await gemini_service.generate_vision_response(
                        auto_res.get("prompt", text),
                        auto_res["image_b64"],
                        mime_type=auto_res.get("mime_type", "image/jpeg"),
                        active_window_title=auto_res.get("active_window"),
                    )
            else:
                full_response = auto_res.get("speech_response", "Directive executed successfully, sir.")
            await websocket.send_json({"type": "stream_delta", "delta": full_response})
            await websocket.send_json({"type": "stream_end", "full_text": full_response})
            await self._send_tts_audio(websocket, full_response)
            return

        # 3. Stateful Circuit-Breaker Failover Streaming with Phase 8 Memory/RAG + Phase 10 Routing
        collected: list[str] = []
        epoch = security_gateway.stop_epoch
        ws_prompt = text
        mem_ctx, _ = memory_rag.build_context_block(text)
        if mem_ctx:
            ws_prompt = f"{mem_ctx}\n\nUser request:\n{text}"

        pref_provider = "gemini"
        route_model = settings.GEMINI_MODEL
        route_cat = "general"
        try:
            from ..phase10.router import model_router
            from ..phase10.learning import adaptive_learning

            cached = model_router.check_response_cache(text, history_len=len(history or []))
            if cached:
                full_response = cached[0]
                intent_dispatcher.record_assistant_reply(full_response)
                await websocket.send_json({"type": "stream_delta", "delta": full_response})
                await websocket.send_json({"type": "stream_end", "full_text": full_response})
                await self._send_tts_audio(websocket, full_response)
                return

            dec = model_router.route_query(
                text,
                preferred_provider="auto",
                has_image=bool(camera_frame_b64),
                history_len=len(history or []),
            )
            if dec.selected_provider in ("gemini", "groq", "local_llama", "offline_local"):
                pref_provider = dec.selected_provider
            route_model = dec.selected_model
            route_cat = dec.complexity.category
        except Exception:
            pass

        t0 = asyncio.get_running_loop().time()
        try:
            async for chunk in ai_failover.stream_with_failover(
                ws_prompt,
                history=history,
                preferred_provider=pref_provider,
                session_id=f"ws_{id(websocket)}",
            ):
                if (
                    self.speech_cancelled.get(websocket, False)
                    or security_gateway.stop_epoch != epoch
                    or security_gateway.is_emergency_stopped()
                ):
                    logger.info("Chat response generation aborted by stop/emergency signal.")
                    await websocket.send_json({"type": "stream_end", "full_text": "".join(collected)})
                    return
                collected.append(chunk)
                await websocket.send_json({"type": "stream_delta", "delta": chunk})
            full_response = "".join(collected).strip()
            if full_response:
                intent_dispatcher.record_assistant_reply(full_response)
                memory_rag.record_turn_async(text, full_response, source="websocket")
                try:
                    from ..phase10.router import model_router
                    from ..phase10.learning import adaptive_learning

                    model_router.store_response_cache(text, full_response, pref_provider)
                    adaptive_learning.record_interaction_eval(
                        query=text,
                        response_text=full_response,
                        provider=pref_provider,
                        model=route_model,
                        latency_sec=max(0.05, asyncio.get_running_loop().time() - t0),
                        category=route_cat,
                        succeeded=True,
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.error(f"WebSocket failover stream failed: {e}")
            full_response = ""

        if not full_response:
            full_response = "I apologize, sir, I did not catch a response from the AI service."
            await websocket.send_json({"type": "stream_delta", "delta": full_response})

        await websocket.send_json({"type": "stream_end", "full_text": full_response})

        # Synthesize audio with Fish Audio Personal Voice (only selected answer)
        await self._send_tts_audio(websocket, full_response)

    async def _process_speech_input(
        self, websocket: WebSocket, b64_audio: str, mime_type: str, auto_respond: bool, history: list
    ):
        try:
            audio_bytes = base64.b64decode(b64_audio)
            await websocket.send_json({"type": "stt_processing"})

            # Transcribe with Gemini
            result = await speech_service.transcribe_audio(audio_bytes, mime_type)
            transcript = result.get("text", "").strip()
            language = result.get("language", "en")

            if not transcript:
                await websocket.send_json({
                    "type": "stt_result",
                    "text": "",
                    "language": language,
                    "error": "No speech detected.",
                })
                return

            await websocket.send_json({
                "type": "stt_result",
                "text": transcript,
                "language": language,
            })

            # If auto_respond is requested, feed recognized speech directly into chat
            if auto_respond and not self.speech_cancelled.get(websocket, False):
                await self._process_chat(websocket, transcript, history)

        except Exception as e:
            logger.error(f"Speech processing error: {e}")
            await websocket.send_json({"type": "error", "message": f"Speech transcription error: {e}"})

manager = WebSocketManager()

