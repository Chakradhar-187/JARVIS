"""
JARVIS Circuit Breaker & LLM API Failover Architecture
Provides unified synchronous and asynchronous failover wrappers between Primary (Gemini)
and Secondary (Groq / 'Grok') inference providers with state preservation, latency SLA
circuit breaking, mid-stream continuation, and half-open recovery probing.
"""

import time
import asyncio
import logging
import threading
import re
from enum import Enum
from typing import Dict, Any, List, Optional, AsyncGenerator

logger = logging.getLogger("jarvis.ai_failover")


class CircuitState(str, Enum):
    CLOSED = "closed"        # Healthy â€” normal primary traffic
    OPEN = "open"            # Tripped â€” bypass primary instantaneously to secondary
    HALF_OPEN = "half_open"  # Cooldown elapsed â€” permit one recovery probe


class ProviderCircuitBreaker:
    """Thread-safe circuit breaker tracking hard errors, quota exhaustion, and latency spikes."""

    def __init__(
        self,
        name: str,
        failure_threshold: int = 2,
        latency_threshold_sec: float = 8.5,
        latency_spike_limit: int = 2,
        recovery_timeout_sec: float = 45.0,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.latency_threshold_sec = latency_threshold_sec
        self.latency_spike_limit = latency_spike_limit
        self.recovery_timeout_sec = recovery_timeout_sec

        self._lock = threading.RLock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._consecutive_latency_spikes = 0
        self._opened_at = 0.0
        self._trip_count = 0
        self._last_trip_reason = ""
        self._avg_latency_sec = 0.0
        self._half_open_probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        with self._lock:
            if self._state == CircuitState.OPEN:
                if time.time() - self._opened_at >= self.recovery_timeout_sec:
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_probe_in_flight = False
            return self._state

    def allow_request(self) -> bool:
        with self._lock:
            st = self.state
            if st == CircuitState.CLOSED:
                return True
            if st == CircuitState.OPEN:
                return False
            # HALF_OPEN: let a single controlled probe through at a time
            if not self._half_open_probe_in_flight:
                self._half_open_probe_in_flight = True
                return True
            return False

    def record_success(self, latency_sec: float) -> None:
        with self._lock:
            if self._avg_latency_sec == 0.0:
                self._avg_latency_sec = latency_sec
            else:
                self._avg_latency_sec = (self._avg_latency_sec * 0.7) + (latency_sec * 0.3)

            if self._state == CircuitState.HALF_OPEN:
                logger.info(f"[CIRCUIT:{self.name}] Recovery probe succeeded ({latency_sec:.2f}s); closing circuit.")
                self._state = CircuitState.CLOSED
                self._consecutive_failures = 0
                self._consecutive_latency_spikes = 0
                self._half_open_probe_in_flight = False
                return

            self._consecutive_failures = 0
            if latency_sec > self.latency_threshold_sec:
                self._consecutive_latency_spikes += 1
                if self._consecutive_latency_spikes >= self.latency_spike_limit:
                    self._trip(
                        f"Sustained latency spike ({latency_sec:.2f}s > {self.latency_threshold_sec}s SLA)"
                    )
            else:
                self._consecutive_latency_spikes = 0

    def record_failure(self, error: Exception | str, immediate_open: bool = False) -> None:
        err_s = str(error)
        low = err_s.lower()
        # Quota exhaustion / auth issues trip immediately; single transient timeouts require threshold hits
        is_hard_exhaustion = any(
            tok in low for tok in ("429", "resource_exhausted", "quota", "rate limit", "api_key_invalid")
        )
        with self._lock:
            self._consecutive_failures += 1
            self._half_open_probe_in_flight = False
            if (
                immediate_open
                or self._state == CircuitState.HALF_OPEN
                or is_hard_exhaustion
                or self._consecutive_failures >= self.failure_threshold
            ):
                self._trip(err_s[:180])

    def _trip(self, reason: str) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = time.time()
        self._trip_count += 1
        self._last_trip_reason = reason
        self._half_open_probe_in_flight = False
        logger.warning(
            f"[CIRCUIT:{self.name}] OPENED (trip #{self._trip_count}, cooldown={self.recovery_timeout_sec}s): {reason}"
        )

    def reset(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._consecutive_latency_spikes = 0
            self._opened_at = 0.0
            self._last_trip_reason = ""
            self._half_open_probe_in_flight = False

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            st = self.state
            rem = 0
            if st == CircuitState.OPEN:
                rem = max(0, int(self.recovery_timeout_sec - (time.time() - self._opened_at)))
            return {
                "provider": self.name,
                "state": st.value,
                "consecutive_failures": self._consecutive_failures,
                "consecutive_latency_spikes": self._consecutive_latency_spikes,
                "trip_count": self._trip_count,
                "cooldown_remaining_sec": rem,
                "avg_latency_ms": round(self._avg_latency_sec * 1000, 1),
                "last_trip_reason": self._last_trip_reason or None,
            }


class LLMFailoverService:
    """
    Unified primary -> secondary failover router with per-session state preservation
    and both synchronous and async/streaming execution paths.
    """

    def __init__(self, primary_timeout_sec: float = 42.0, secondary_timeout_sec: float = 20.0):
        self.primary_timeout_sec = primary_timeout_sec
        self.secondary_timeout_sec = secondary_timeout_sec
        self.gemini_breaker = ProviderCircuitBreaker(
            name="gemini",
            failure_threshold=2,
            latency_threshold_sec=25.0,
            latency_spike_limit=3,
            recovery_timeout_sec=35.0,
        )
        self.groq_breaker = ProviderCircuitBreaker(name="groq", failure_threshold=3, latency_threshold_sec=15.0)
        self.nvidia_breaker = ProviderCircuitBreaker(name="nvidia", failure_threshold=2, latency_threshold_sec=22.0, recovery_timeout_sec=45.0)
        self.openrouter_breaker = ProviderCircuitBreaker(name="openrouter", failure_threshold=2, latency_threshold_sec=22.0, recovery_timeout_sec=45.0)
        self._lock = threading.RLock()
        self._session_state: Dict[str, Dict[str, Any]] = {}

    def _update_session_state(
        self,
        session_id: Optional[str],
        provider: str,
        failed_over: bool,
        reason: Optional[str] = None,
    ) -> None:
        if not session_id:
            return
        with self._lock:
            prev = self._session_state.get(session_id, {"failover_count": 0})
            self._session_state[session_id] = {
                "active_provider": provider,
                "failed_over": failed_over,
                "failover_count": prev["failover_count"] + (1 if failed_over else 0),
                "last_reason": reason,
                "updated_at": time.time(),
            }
            if len(self._session_state) > 100:
                oldest = min(self._session_state.items(), key=lambda kv: kv[1]["updated_at"])[0]
                self._session_state.pop(oldest, None)

    @staticmethod
    def _clean_code_if_requested(text: str, strip_fences: bool = False) -> str:
        out = (text or "").strip()
        if strip_fences:
            out = re.sub(r"<think>.*?</think>", "", out, flags=re.DOTALL).strip()
            out = re.sub(r"^```[a-zA-Z0-9\+\#]*\s*\n?", "", out)
            out = re.sub(r"\n?```\s*$", "", out).strip()
        return out

    def _run_gemini_sync(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.7,
    ) -> str:
        from google.genai import types
        from ..config import settings
        from .gemini_service import gemini_service, get_ordered_models, demote_model

        if not gemini_service.is_available or not gemini_service.client:
            raise RuntimeError(gemini_service.get_status().get("cooldown_reason") or "Gemini unavailable")

        from ..phase16.identity import identity_manager

        contents = gemini_service._build_contents(prompt, history)
        cfg = types.GenerateContentConfig(
            system_instruction=system_instruction if system_instruction is not None else identity_manager.get_system_prompt(offline=False),
            temperature=temperature,
            max_output_tokens=max_tokens,
        )

        last_err: Optional[Exception] = None
        try:
            from ..phase10.router import model_router
            ordered = model_router.get_ordered_models_for_task(prompt, "gemini")
        except Exception:
            ordered = get_ordered_models(gemini_service.model)

        for model_name in ordered:
            try:
                res = gemini_service.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=cfg,
                )
                txt = (res.text or "").strip()
                if txt:
                    um = getattr(res, "usage_metadata", None)
                    gemini_service.last_usage = {
                        "model": model_name,
                        "prompt_tokens": int(getattr(um, "prompt_token_count", 0) or 0),
                        "completion_tokens": int(getattr(um, "candidates_token_count", 0) or 0),
                        "total_tokens": int(getattr(um, "total_token_count", 0) or 0),
                    }
                    return txt
            except Exception as e:
                last_err = e
                if gemini_service._is_retryable_model_error(e):
                    demote_model(model_name)
                else:
                    break
        if last_err:
            raise last_err
        raise RuntimeError("Gemini returned empty response.")

    def _run_groq_sync(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.7,
    ) -> str:
        from ..config import settings
        from .groq_service import groq_service

        if not groq_service.is_available or not groq_service.client:
            raise RuntimeError("Groq service unavailable")

        from ..phase16.identity import identity_manager

        messages: List[Dict[str, str]] = []
        sys_msg = system_instruction if system_instruction is not None else identity_manager.get_system_prompt(offline=False)
        if sys_msg:
            messages.append({"role": "system", "content": sys_msg})
        if history:
            for msg in history:
                role = "user" if msg.get("role") == "user" else "assistant"
                content = (msg.get("content") or "").strip()
                if content:
                    messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": prompt})

        last_err: Optional[Exception] = None
        try:
            from ..phase10.router import model_router
            ordered_groq = model_router.get_ordered_models_for_task(prompt, "groq")
        except Exception:
            ordered_groq = groq_service._candidate_models()

        for model_name in ordered_groq:
            try:
                res = groq_service.client.chat.completions.create(
                    messages=messages,
                    model=model_name,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=self.secondary_timeout_sec,
                )
                txt = groq_service._clean_output(res.choices[0].message.content)
                if txt:
                    usg = getattr(res, "usage", None)
                    groq_service.last_usage = {
                        "model": model_name,
                        "prompt_tokens": int(getattr(usg, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(usg, "completion_tokens", 0) or 0),
                        "total_tokens": int(getattr(usg, "total_tokens", 0) or 0),
                    }
                    return txt
            except Exception as e:
                last_err = e
                logger.warning(f"[FAILOVER:groq] Model '{model_name}' failed: {e}")
        if last_err:
            raise last_err
        raise RuntimeError("Groq returned empty response.")

    def generate_sync(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        preferred_provider: str = "gemini",
        session_id: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.7,
        strip_fences: bool = False,
    ) -> Dict[str, Any]:
        """
        Synchronous circuit-breaker failover wrapper usable from desktop automation,
        Notepad code generation, and sync worker threads.
        """
        pref = (preferred_provider or "gemini").lower().strip()
        if pref == "grok":
            pref = "groq"

        # Phase 11 Complete Offline Routing (sync): ZERO cloud API calls when offline or local_llama requested
        from ..phase11.local_llm import local_llm_engine

        if local_llm_engine.is_effectively_offline() or pref in ("local_llama", "offline_local"):
            try:
                if local_llm_engine.is_model_available():
                    loc = local_llm_engine.generate_chat(
                        prompt, history=history, system_prompt=system_instruction, max_tokens=min(512, max_tokens)
                    )
                    if loc.get("success"):
                        txt = self._clean_code_if_requested(loc["text"], strip_fences=strip_fences)
                        self._update_session_state(session_id, "local_llama", failed_over=(pref not in ("local_llama", "offline_local")))
                        return {
                            "success": True,
                            "provider": loc["provider"],
                            "text": txt,
                            "latency_sec": loc.get("latency_sec", 0.0),
                            "failed_over": (pref not in ("local_llama", "offline_local")),
                            "offline": True,
                        }
                err_msg = "Local offline LLM did not return a response, sir."
            except Exception as le:
                err_msg = f"Local offline LLM unavailable: {le}"
                logger.warning("Phase 11 sync local_llm error (offline strict boundary): %s", le)
            if local_llm_engine.is_effectively_offline():
                return {"success": False, "provider": "offline_local", "text": "", "error": err_msg, "offline": True}

        def _rec_sync_trace(prov: str, status: str, resp_txt: str, lat_s: float, u: Dict[str, Any], retries: int = 0) -> None:
            try:
                from ..phase8.trace_store import trace_store
                trace_store.record_quick_trace(
                    source=session_id or "sync_llm",
                    query=prompt,
                    response_preview=resp_txt,
                    model=str(u.get("model") or prov),
                    provider=prov,
                    status=status,
                    latency_ms=lat_s * 1000.0,
                    prompt_tokens=int(u.get("prompt_tokens") or 0),
                    completion_tokens=int(u.get("completion_tokens") or 0),
                    total_tokens=int(u.get("total_tokens") or 0),
                    retries=retries,
                )
            except Exception:
                pass

        # Direct secondary preference skips primary cleanly
        if pref == "groq":
            from .groq_service import groq_service
            try:
                t0 = time.time()
                txt = self._clean_code_if_requested(
                    self._run_groq_sync(prompt, history, system_instruction, max_tokens, temperature),
                    strip_fences=strip_fences,
                )
                lat = time.time() - t0
                self.groq_breaker.record_success(lat)
                self._update_session_state(session_id, "groq", failed_over=False)
                _rec_sync_trace("groq", "completed", txt, lat, groq_service.last_usage)
                return {"success": True, "provider": "groq", "text": txt, "latency_sec": lat, "failed_over": False}
            except Exception as e:
                self.groq_breaker.record_failure(e)
                _rec_sync_trace("groq", "failed", str(e), 0.0, {})
                return {"success": False, "provider": "none", "text": "", "error": str(e), "failed_over": False}

        # Try Gemini primary if circuit breaker allows
        gemini_err: Optional[str] = None
        if self.gemini_breaker.allow_request():
            from .gemini_service import gemini_service
            t0 = time.time()
            try:
                txt = self._clean_code_if_requested(
                    self._run_gemini_sync(prompt, history, system_instruction, max_tokens, temperature),
                    strip_fences=strip_fences,
                )
                lat = time.time() - t0
                self.gemini_breaker.record_success(lat)
                if txt:
                    self._update_session_state(session_id, "gemini", failed_over=False)
                    _rec_sync_trace("gemini", "completed", txt, lat, gemini_service.last_usage)
                    return {
                        "success": True,
                        "provider": "gemini",
                        "text": txt,
                        "latency_sec": lat,
                        "failed_over": False,
                    }
            except Exception as e:
                gemini_err = str(e)
                self.gemini_breaker.record_failure(e)
                logger.warning(f"[FAILOVER] Primary Gemini sync error; failing over cleanly to Groq: {e}")
        else:
            gemini_err = self.gemini_breaker.get_status().get("last_trip_reason") or "Gemini circuit OPEN"
            logger.info(f"[FAILOVER] Gemini circuit OPEN — instant transition to Groq ({gemini_err}).")

        # Instant failover to Groq with preserved history/prompt context
        if self.groq_breaker.allow_request():
            from .groq_service import groq_service
            t1 = time.time()
            try:
                txt = self._clean_code_if_requested(
                    self._run_groq_sync(prompt, history, system_instruction, max_tokens, temperature),
                    strip_fences=strip_fences,
                )
                lat = time.time() - t1
                self.groq_breaker.record_success(lat)
                self._update_session_state(session_id, "groq", failed_over=True, reason=gemini_err)
                _rec_sync_trace("groq_failover", "completed", txt, lat, groq_service.last_usage, retries=1)
                return {
                    "success": True,
                    "provider": "groq",
                    "text": txt,
                    "latency_sec": lat,
                    "failed_over": True,
                    "failover_reason": gemini_err,
                }
            except Exception as e2:
                self.groq_breaker.record_failure(e2)
                _rec_sync_trace("none", "failed", f"{gemini_err} | {e2}", 0.0, {}, retries=1)

        # Phase 18: Optional free-only NVIDIA Nemotron -> OpenRouter :free sync failover
        p18_errs = [str(gemini_err or "")]
        try:
            from ..phase18.free_providers import nvidia_provider, openrouter_provider

            if nvidia_provider.is_available and self.nvidia_breaker.allow_request():
                tn = time.time()
                try:
                    txt = self._clean_code_if_requested(
                        nvidia_provider.generate_sync(prompt, history=history, system_instruction=system_instruction, max_tokens=max_tokens, temperature=temperature),
                        strip_fences=strip_fences,
                    )
                    lat = time.time() - tn
                    self.nvidia_breaker.record_success(lat)
                    self._update_session_state(session_id, "nvidia", failed_over=True, reason=gemini_err)
                    _rec_sync_trace("nvidia_failover", "completed", txt, lat, nvidia_provider.last_usage, retries=2)
                    return {"success": True, "provider": "nvidia", "text": txt, "latency_sec": lat, "failed_over": True, "free_verified": True}
                except Exception as en:
                    self.nvidia_breaker.record_failure(en)
                    p18_errs.append(f"nvidia:{en}")

            if openrouter_provider.is_available and self.openrouter_breaker.allow_request():
                to = time.time()
                try:
                    txt = self._clean_code_if_requested(
                        openrouter_provider.generate_sync(prompt, history=history, system_instruction=system_instruction, max_tokens=max_tokens, temperature=temperature),
                        strip_fences=strip_fences,
                    )
                    lat = time.time() - to
                    self.openrouter_breaker.record_success(lat)
                    self._update_session_state(session_id, "openrouter", failed_over=True, reason=gemini_err)
                    _rec_sync_trace("openrouter_failover", "completed", txt, lat, openrouter_provider.last_usage, retries=3)
                    return {"success": True, "provider": "openrouter", "text": txt, "latency_sec": lat, "failed_over": True, "free_verified": True}
                except Exception as eo:
                    self.openrouter_breaker.record_failure(eo)
                    p18_errs.append(f"openrouter:{eo}")
        except Exception:
            pass

        return {
            "success": False,
            "provider": "none",
            "text": "",
            "failed_over": True,
            "error": f"All cloud circuit breakers open/unavailable ({' | '.join(x for x in p18_errs if x)})",
        }

    async def generate_async(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        preferred_provider: str = "gemini",
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Async circuit-breaker failover execution for REST /chat and fallback WebSocket turns."""
        from .gemini_service import gemini_service
        from .groq_service import groq_service

        pref = (preferred_provider or "gemini").lower().strip()
        if pref == "grok":
            pref = "groq"

        # Phase 11 Complete Offline Routing (async): ZERO cloud API calls when offline or local_llama selected
        from ..phase11.local_llm import local_llm_engine

        if local_llm_engine.is_effectively_offline() or pref in ("local_llama", "offline_local"):
            try:
                if local_llm_engine.is_model_available():
                    loc = await asyncio.to_thread(
                        local_llm_engine.generate_chat,
                        prompt,
                        history=history,
                        max_tokens=320,
                    )
                    if loc.get("success"):
                        self._update_session_state(session_id, "local_llama", failed_over=(pref not in ("local_llama", "offline_local")))
                        return {
                            "success": True,
                            "provider": loc["provider"],
                            "response": loc["text"],
                            "latency_sec": loc.get("latency_sec", 0.0),
                            "failed_over": (pref not in ("local_llama", "offline_local")),
                            "offline": True,
                        }
                err_msg = "Local offline LLM did not return a response, sir."
            except Exception as le:
                err_msg = f"Local offline LLM error: {le}"
                logger.warning("Phase 11 async local_llm error (offline strict boundary): %s", le)
            if local_llm_engine.is_effectively_offline():
                return {"success": False, "provider": "offline_local", "response": "", "error": err_msg, "offline": True}

        def _rec_async_trace(prov: str, status: str, resp_txt: str, lat_s: float, u: Dict[str, Any], retries: int = 0) -> None:
            try:
                from ..phase8.trace_store import trace_store
                trace_store.record_quick_trace(
                    source=session_id or "async_chat",
                    query=prompt,
                    response_preview=resp_txt,
                    model=str(u.get("model") or prov),
                    provider=prov,
                    status=status,
                    latency_ms=lat_s * 1000.0,
                    prompt_tokens=int(u.get("prompt_tokens") or 0),
                    completion_tokens=int(u.get("completion_tokens") or 0),
                    total_tokens=int(u.get("total_tokens") or 0),
                    retries=retries,
                )
            except Exception:
                pass

        if pref == "groq":
            t0 = time.time()
            try:
                txt = await asyncio.wait_for(
                    groq_service.generate_response(prompt, history),
                    timeout=self.secondary_timeout_sec,
                )
                lat = time.time() - t0
                self.groq_breaker.record_success(lat)
                self._update_session_state(session_id, "groq", failed_over=False)
                _rec_async_trace("groq", "completed", txt, lat, getattr(groq_service, "last_usage", {}))
                return {"success": True, "provider": "groq", "response": txt, "latency_sec": lat, "failed_over": False}
            except Exception as e:
                self.groq_breaker.record_failure(e)
                _rec_async_trace("groq", "failed", str(e), 0.0, {})
                return {"success": False, "provider": "none", "response": "", "error": str(e), "failed_over": False}

        # Phase 18: Direct preference for NVIDIA Nemotron or OpenRouter free-only providers
        if pref in ("nvidia", "openrouter"):
            from ..phase18.free_providers import nvidia_provider, openrouter_provider

            prov_obj = nvidia_provider if pref == "nvidia" else openrouter_provider
            br_obj = self.nvidia_breaker if pref == "nvidia" else self.openrouter_breaker
            if prov_obj.is_available and br_obj.allow_request():
                t0 = time.time()
                try:
                    txt = await prov_obj.generate_response(prompt, history, timeout_sec=24.0)
                    lat = time.time() - t0
                    br_obj.record_success(lat)
                    self._update_session_state(session_id, pref, failed_over=False)
                    _rec_async_trace(pref, "completed", txt, lat, prov_obj.last_usage)
                    return {"success": True, "provider": pref, "response": txt, "latency_sec": lat, "failed_over": False, "free_verified": True}
                except Exception as ep:
                    br_obj.record_failure(ep)
                    _rec_async_trace(pref, "failed", str(ep), 0.0, {})

        gemini_err: Optional[str] = None
        if self.gemini_breaker.allow_request() and gemini_service.is_available:
            t0 = time.time()
            try:
                txt = await asyncio.wait_for(
                    gemini_service.generate_response(prompt, history),
                    timeout=self.primary_timeout_sec,
                )
                lat = time.time() - t0
                self.gemini_breaker.record_success(lat)
                self._update_session_state(session_id, "gemini", failed_over=False)
                _rec_async_trace("gemini", "completed", txt, lat, getattr(gemini_service, "last_usage", {}))
                return {"success": True, "provider": "gemini", "response": txt, "latency_sec": lat, "failed_over": False}
            except asyncio.TimeoutError:
                gemini_err = f"Primary Gemini exceeded {self.primary_timeout_sec}s latency limit"
                # Do NOT trip circuit open on a single timeout; wait for threshold/hard exhaustion
                self.gemini_breaker.record_failure(gemini_err, immediate_open=False)
                logger.warning(f"[FAILOVER] {gemini_err}; failing over cleanly to Groq for this turn.")
            except Exception as e:
                gemini_err = str(e)
                self.gemini_breaker.record_failure(e)
                logger.warning(f"[FAILOVER] Primary Gemini failed ({e}); failing over instantaneously to Groq.")
        else:
            gemini_err = self.gemini_breaker.get_status().get("last_trip_reason") or "Gemini circuit OPEN or in cooldown"

        # State-preserving failover to secondary (Groq) — honor circuit breaker to prevent repeated 429s!
        if groq_service.is_available and self.groq_breaker.allow_request():
            t1 = time.time()
            try:
                txt = await asyncio.wait_for(
                    groq_service.generate_response(prompt, history),
                    timeout=self.secondary_timeout_sec,
                )
                lat = time.time() - t1
                self.groq_breaker.record_success(lat)
                self._update_session_state(session_id, "groq", failed_over=True, reason=gemini_err)
                _rec_async_trace("groq_failover", "completed", txt, lat, getattr(groq_service, "last_usage", {}), retries=1)
                return {
                    "success": True,
                    "provider": "groq",
                    "response": txt,
                    "latency_sec": lat,
                    "failed_over": True,
                    "failover_reason": gemini_err,
                }
            except Exception as e2:
                self.groq_breaker.record_failure(e2)
                _rec_async_trace("none", "failed", f"{gemini_err} | {e2}", 0.0, {}, retries=1)

        # Phase 18: Optional free-only NVIDIA Nemotron & OpenRouter :free failover before local LLM
        try:
            from ..phase18.free_providers import nvidia_provider, openrouter_provider

            for p_name, p_obj, p_br, r_idx in (
                ("nvidia", nvidia_provider, self.nvidia_breaker, 2),
                ("openrouter", openrouter_provider, self.openrouter_breaker, 3),
            ):
                if p_obj.is_available and p_br.allow_request():
                    tp = time.time()
                    try:
                        txt = await p_obj.generate_response(prompt, history, timeout_sec=24.0)
                        lat = time.time() - tp
                        p_br.record_success(lat)
                        self._update_session_state(session_id, p_name, failed_over=True, reason=gemini_err)
                        _rec_async_trace(f"{p_name}_failover", "completed", txt, lat, p_obj.last_usage, retries=r_idx)
                        return {
                            "success": True,
                            "provider": p_name,
                            "response": txt,
                            "latency_sec": lat,
                            "failed_over": True,
                            "free_verified": True,
                            "failover_reason": gemini_err,
                        }
                    except Exception as ep:
                        p_br.record_failure(ep)
                        logger.warning("[FAILOVER] Free provider %s failed: %s", p_name, ep)
        except Exception:
            pass

        # Phase 10/11 Step 3 Fallback: Local GGUF LLM -> Optional Ollama -> Offline Local RAG
        try:
            from ..phase11.local_llm import local_llm_engine

            if local_llm_engine.is_model_available():
                loc = await asyncio.to_thread(local_llm_engine.generate_chat, prompt, history=history, max_tokens=320)
                if loc.get("success"):
                    self._update_session_state(session_id, "local_llama", failed_over=True, reason=gemini_err)
                    return {
                        "success": True,
                        "provider": loc["provider"],
                        "response": loc["text"],
                        "latency_sec": loc.get("latency_sec", 0.0),
                        "failed_over": True,
                        "offline": True,
                        "failover_reason": gemini_err,
                    }
        except Exception:
            pass

        try:
            from ..phase10.offline import offline_intelligence

            ollama_models = offline_intelligence.list_ollama_models_cached()
            if ollama_models and pref != "offline_local":
                ol_res = await asyncio.to_thread(
                    offline_intelligence.generate_ollama_sync,
                    prompt,
                    model=str(ollama_models[0].get("name") or "qwen2.5:1.5b"),
                    history=history,
                )
                if ol_res.get("success") and ol_res.get("text"):
                    _rec_async_trace(
                        "ollama_fallback",
                        "completed",
                        ol_res["text"],
                        float(ol_res.get("latency_sec") or 0.0),
                        {
                            "model": ol_res.get("model"),
                            "prompt_tokens": ol_res.get("prompt_tokens", 0),
                            "completion_tokens": ol_res.get("completion_tokens", 0),
                        },
                        retries=2,
                    )
                    return {
                        "success": True,
                        "provider": f"ollama:{ol_res.get('model')}",
                        "response": ol_res["text"],
                        "latency_sec": ol_res.get("latency_sec", 0.0),
                        "failed_over": True,
                        "failover_reason": gemini_err,
                    }

            off_res = await asyncio.to_thread(offline_intelligence.generate_offline_response, prompt)
            if off_res.get("success"):
                _rec_async_trace("offline_local", "completed", off_res["text"], 0.01, {"model": "jarvis-local-fts5"}, retries=2)
                return {
                    "success": True,
                    "provider": off_res.get("provider", "offline_local"),
                    "response": off_res["text"],
                    "latency_sec": 0.01,
                    "failed_over": True,
                    "failover_reason": gemini_err,
                }
        except Exception:
            pass

        return {"success": False, "provider": "none", "response": "", "error": f"All providers unavailable: {gemini_err}"}

    async def stream_with_failover(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        preferred_provider: str = "gemini",
        session_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Streams tokens from primary (Gemini) and performs instantaneous, state-preserving
        mid-session failover to secondary (Groq) if Gemini errors or stalls mid-stream.
        """
        from .gemini_service import gemini_service
        from .groq_service import groq_service

        pref = (preferred_provider or "gemini").lower().strip()
        if pref == "grok":
            pref = "groq"

        # Phase 11 Complete Offline Streaming: ZERO cloud API calls when offline
        from ..phase11.local_llm import local_llm_engine

        if local_llm_engine.is_effectively_offline() or pref in ("local_llama", "offline_local"):
            try:
                if local_llm_engine.is_model_available():
                    loc = await asyncio.to_thread(
                        local_llm_engine.generate_chat,
                        prompt,
                        history=history,
                        max_tokens=320,
                    )
                    txt = (loc.get("text") or "").strip()
                    if txt:
                        self._update_session_state(session_id, "local_llama", failed_over=(pref not in ("local_llama", "offline_local")))
                        for i, w in enumerate(txt.split(" ")):
                            yield (" " if i > 0 else "") + w
                        return
                err_txt = "Offline local AI model could not generate a response cleanly, sir."
            except Exception as le:
                err_txt = f"Offline local AI model error: {le}"
                logger.warning("Phase 11 stream local_llm error (offline strict boundary): %s", le)
            if local_llm_engine.is_effectively_offline():
                yield err_txt
                return

        emitted_chunks: List[str] = []
        gemini_err: Optional[str] = None
        groq_err: Optional[str] = None

        # Order streaming cloud providers according to model_router preference + live breakers
        if pref == "groq":
            provider_order = ["groq", "gemini", "nvidia", "openrouter"]
        elif pref == "nvidia":
            provider_order = ["nvidia", "groq", "gemini", "openrouter"]
        elif pref == "openrouter":
            provider_order = ["openrouter", "groq", "nvidia", "gemini"]
        else:
            provider_order = ["gemini", "groq", "nvidia", "openrouter"]

        for p_idx, prov_name in enumerate(provider_order):
            continuation_history = list(history or [])
            continuation_prompt = prompt
            if emitted_chunks:
                partial = "".join(emitted_chunks).strip()
                continuation_history.append({"role": "user", "content": prompt})
                continuation_history.append({"role": "assistant", "content": partial})
                continuation_prompt = "Continue seamlessly from the exact point where your previous sentence ended, without repeating it."

            if prov_name == "gemini" and self.gemini_breaker.allow_request() and gemini_service.is_available:
                t0 = time.time()
                before_cnt = len(emitted_chunks)
                try:
                    async for delta in gemini_service.generate_response_stream(continuation_prompt, continuation_history):
                        if time.time() - t0 > self.primary_timeout_sec and len(emitted_chunks) == before_cnt:
                            raise TimeoutError(f"Gemini stream stalled past {self.primary_timeout_sec}s")
                        emitted_chunks.append(delta)
                        yield delta
                    dt_ms = (time.time() - t0) * 1000.0
                    self.gemini_breaker.record_success(dt_ms / 1000.0)
                    self._update_session_state(session_id, "gemini", failed_over=(p_idx > 0 or bool(groq_err)))
                    return
                except Exception as e:
                    gemini_err = str(e)
                    self.gemini_breaker.record_failure(e)
                    logger.warning(f"[FAILOVER] Gemini stream failed ({e}); advancing to next free provider.")
                    continue

            if prov_name == "groq" and self.groq_breaker.allow_request() and groq_service.is_available:
                t1 = time.time()
                before_cnt = len(emitted_chunks)
                try:
                    groq_pref_model: Optional[str] = None
                    try:
                        from ..phase10.router import model_router
                        ord_m = model_router.get_ordered_models_for_task(continuation_prompt, "groq")
                        if ord_m:
                            groq_pref_model = ord_m[0]
                    except Exception:
                        pass
                    async for delta in groq_service.generate_response_stream(
                        continuation_prompt,
                        continuation_history,
                        preferred_model=groq_pref_model,
                    ):
                        emitted_chunks.append(delta)
                        yield delta
                    if len(emitted_chunks) > before_cnt:
                        dt_ms = (time.time() - t1) * 1000.0
                        self.groq_breaker.record_success(dt_ms / 1000.0)
                        self._update_session_state(session_id, "groq", failed_over=(p_idx > 0 or bool(gemini_err)), reason=gemini_err)
                        try:
                            from ..phase8.trace_store import trace_store
                            u = getattr(groq_service, "last_usage", {})
                            trace_store.record_quick_trace(
                                source=session_id or "stream_chat",
                                query=prompt,
                                response_preview="".join(emitted_chunks),
                                model=str(u.get("model") or "groq"),
                                provider="groq" if p_idx == 0 else "groq_failover",
                                latency_ms=dt_ms,
                                prompt_tokens=int(u.get("prompt_tokens") or 0),
                                completion_tokens=int(u.get("completion_tokens") or 0),
                                total_tokens=int(u.get("total_tokens") or 0),
                                retries=p_idx,
                            )
                        except Exception:
                            pass
                        return
                except Exception as e2:
                    groq_err = str(e2)
                    self.groq_breaker.record_failure(e2)
                    logger.warning(f"[FAILOVER] Groq stream failed ({e2}); advancing to next free provider.")
                    continue

            if prov_name in ("nvidia", "openrouter"):
                try:
                    from ..phase18.free_providers import nvidia_provider, openrouter_provider

                    p_obj = nvidia_provider if prov_name == "nvidia" else openrouter_provider
                    p_br = self.nvidia_breaker if prov_name == "nvidia" else self.openrouter_breaker
                    if p_obj.is_available and p_br.allow_request():
                        tp = time.time()
                        txt = await p_obj.generate_response(continuation_prompt, continuation_history, timeout_sec=24.0)
                        if txt:
                            dt_ms = (time.time() - tp) * 1000.0
                            p_br.record_success(dt_ms / 1000.0)
                            self._update_session_state(session_id, prov_name, failed_over=(p_idx > 0), reason=gemini_err or groq_err)
                            for i, w in enumerate(txt.split(" ")):
                                delta = (" " if i > 0 else "") + w
                                emitted_chunks.append(delta)
                                yield delta
                            return
                except Exception as ep:
                    p_br.record_failure(ep)
                    logger.warning(f"[FAILOVER] Free provider {prov_name} failed: {ep}")
                    continue

        # Phase 11/10 offline fallback streaming when all cloud APIs fail
        if not emitted_chunks:
            try:
                from ..phase11.local_llm import local_llm_engine

                if local_llm_engine.is_model_available():
                    loc = await asyncio.to_thread(local_llm_engine.generate_chat, prompt, history=history, max_tokens=320)
                    if loc.get("text"):
                        yield loc["text"]
                        return
            except Exception:
                pass
            try:
                from ..phase10.offline import offline_intelligence

                off = await asyncio.to_thread(offline_intelligence.generate_offline_response, prompt)
                off_txt = (off.get("text") or "").strip()
                if off_txt:
                    yield off_txt
                    return
            except Exception:
                pass
        raise RuntimeError(f"Failover streaming failed (Gemini: {gemini_err} | Groq: {groq_err})")

    def get_status(self) -> Dict[str, Any]:
        return {
            "gemini": self.gemini_breaker.get_status(),
            "groq": self.groq_breaker.get_status(),
            "nvidia": self.nvidia_breaker.get_status(),
            "openrouter": self.openrouter_breaker.get_status(),
            "active_sessions": len(self._session_state),
        }


ai_failover = LLMFailoverService()


