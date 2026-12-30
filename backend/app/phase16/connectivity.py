"""
Phase 16 Real Internet Connectivity Monitor.

Strictly decouples genuine network reachability (TCP probes to public resolvers/TTS host)
from LLM cloud API quota failures (HTTP 429, rate limits, open circuit breakers).

Key guarantees:
  - Gemini/Groq 429 quota exhaustion or open circuit breakers NEVER flip internet_online to False.
  - Internet disconnection NEVER switches the active identity from JARVIS to ULTRON.
  - Transitions online -> offline after 2 consecutive probe failures (anti-flap hysteresis).
  - Transitions offline -> online immediately on the first successful probe.
  - Supports explicit manual/test overrides ("auto" | "online" | "offline").
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.phase16.connectivity")

_DEFAULT_PROBES: Tuple[Tuple[str, int], ...] = (
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
    ("api.fish.audio", 443),
)


class ConnectivityMonitor:
    """Lightweight daemon monitor for actual internet reachability."""

    def __init__(
        self,
        *,
        poll_interval_sec: float = 5.0,
        probe_timeout_sec: float = 1.5,
        fail_threshold: int = 2,
    ) -> None:
        self._lock = threading.RLock()
        self._poll_interval = max(0.5, float(poll_interval_sec))
        self._probe_timeout = max(0.25, float(probe_timeout_sec))
        self._fail_threshold = max(1, int(fail_threshold))
        self._override: Optional[bool] = None  # None=auto, True=forced online, False=forced offline
        self._internet_online: bool = True
        self._consecutive_failures: int = 0
        self._last_probe_at: float = 0.0
        self._last_change_at: float = time.time()
        self._last_latency_ms: float = 0.0
        self._last_probe_host: str = ""
        self._running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self._custom_probe_fn: Optional[Callable[[], Tuple[bool, float, str]]] = None

    def register_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def set_probe_fn(self, fn: Optional[Callable[[], Tuple[bool, float, str]]]) -> None:
        """Allow deterministic unit tests to inject simulated network disconnect/reconnect."""
        with self._lock:
            self._custom_probe_fn = fn

    def _run_probe_once(self) -> Tuple[bool, float, str]:
        with self._lock:
            custom = self._custom_probe_fn
        if custom is not None:
            return custom()
        for host, port in _DEFAULT_PROBES:
            t0 = time.perf_counter()
            try:
                infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
                if infos:
                    af, socktype, proto, _, sockaddr = infos[0]
                    with socket.socket(af, socktype, proto) as sock:
                        sock.settimeout(self._probe_timeout)
                        sock.connect(sockaddr)
                    ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    return True, ms, f"{host}:{port}"
            except OSError:
                continue
        return False, 0.0, "none"

    def probe_now(self, *, force: bool = True) -> Dict[str, Any]:
        """Run an immediate reachability probe (respecting explicit override)."""
        with self._lock:
            override = self._override
            age = time.time() - self._last_probe_at
            if override is not None:
                self._last_probe_at = time.time()
                return self.get_status()
            if not force and self._last_probe_at > 0 and age < self._poll_interval:
                return self.get_status()

        ok, ms, host = self._run_probe_once()
        changed = False
        now = time.time()
        with self._lock:
            if self._override is not None:
                return self.get_status()
            prev = self._internet_online
            self._last_probe_at = now
            self._last_latency_ms = ms
            self._last_probe_host = host
            if ok:
                self._consecutive_failures = 0
                self._internet_online = True
            else:
                self._consecutive_failures += 1
                if self._consecutive_failures >= self._fail_threshold:
                    self._internet_online = False
            if self._internet_online != prev:
                self._last_change_at = now
                changed = True
        if changed:
            logger.info(
                "[PHASE16] Internet connectivity transitioned -> %s (probe=%s, latency=%.1fms)",
                "ONLINE" if self._internet_online else "OFFLINE",
                host,
                ms,
            )
            self._notify()
        return self.get_status()

    def set_override(self, mode: Optional[str]) -> Dict[str, Any]:
        """Set override mode: 'auto'/None, 'online', or 'offline'."""
        norm = (mode or "auto").strip().lower()
        changed = False
        now = time.time()
        with self._lock:
            prev = self._internet_online
            if norm in ("auto", "none", ""):
                self._override = None
            elif norm in ("online", "true", "on"):
                self._override = True
                self._internet_online = True
                self._consecutive_failures = 0
            elif norm in ("offline", "false", "off"):
                self._override = False
                self._internet_online = False
            else:
                raise ValueError(f"Unsupported connectivity override: {mode!r}")
            if self._internet_online != prev:
                self._last_change_at = now
                changed = True
        # Keep Phase 11 local_llm_engine strictly synchronized with AUTO / ONLINE / OFFLINE selection
        try:
            from ..phase11.local_llm import local_llm_engine

            if norm in ("auto", "none", ""):
                local_llm_engine.set_offline_mode(None)
            elif norm in ("online", "true", "on"):
                local_llm_engine.set_offline_mode(False)
            elif norm in ("offline", "false", "off"):
                local_llm_engine.set_offline_mode(True)
        except Exception:
            pass
        if norm in ("auto", "none", ""):
            self.probe_now(force=True)
            self._notify()
        elif changed:
            logger.info(
                "[PHASE16] Connectivity override -> %s (effective=%s)",
                norm,
                "ONLINE" if self._internet_online else "OFFLINE",
            )
            self._notify()
        else:
            self._notify()
        return self.get_status()

    def is_online(self, *, probe_if_stale: bool = False) -> bool:
        with self._lock:
            if self._override is not None:
                return bool(self._override)
            stale = self._last_probe_at == 0.0 or (time.time() - self._last_probe_at) > max(12.0, self._poll_interval * 3)
            cur = self._internet_online
        if probe_if_stale and stale and not self._running:
            return bool(self.probe_now(force=True)["internet_online"])
        return cur

    def _ai_provider_diagnostics(self) -> Dict[str, Any]:
        """Informational-only LLM quota/breaker telemetry (NEVER flips internet_online)."""
        try:
            from ..services.ai_failover import ai_failover
            from ..services.gemini_service import gemini_service
            from ..services.groq_service import groq_service

            gem_allow = ai_failover.gemini_breaker.allow_request()
            groq_allow = ai_failover.groq_breaker.allow_request()
            degraded = not (gemini_service.is_available and gem_allow) or not (groq_service.is_available and groq_allow)
            all_down = not ((gemini_service.is_available and gem_allow) or (groq_service.is_available and groq_allow))
            return {
                "ai_providers_degraded": degraded,
                "all_cloud_llm_breakers_open": all_down,
                "gemini_available": bool(gemini_service.is_available and gem_allow),
                "groq_available": bool(groq_service.is_available and groq_allow),
            }
        except Exception:
            return {
                "ai_providers_degraded": False,
                "all_cloud_llm_breakers_open": False,
                "gemini_available": True,
                "groq_available": True,
            }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            online = bool(self._override) if self._override is not None else self._internet_online
            source = (
                "forced_online"
                if self._override is True
                else "forced_offline"
                if self._override is False
                else "probe"
            )
            payload = {
                "internet_online": online,
                "source": source,
                "override": "auto" if self._override is None else ("online" if self._override else "offline"),
                "consecutive_failures": self._consecutive_failures,
                "last_probe_at": self._last_probe_at,
                "last_change_at": self._last_change_at,
                "last_latency_ms": self._last_latency_ms,
                "last_probe_host": self._last_probe_host,
                "monitor_running": self._running,
            }
        payload.update(self._ai_provider_diagnostics())
        return payload

    def _notify(self) -> None:
        status = self.get_status()
        # Keep local_llm_engine offline flag synchronized without confusing quota exhaustion
        try:
            from .identity import identity_manager

            identity_manager.sync_orb_file()
            colors = identity_manager.get_color_state(internet_online=status["internet_online"])
            msg = {
                "type": "connectivity_state",
                **status,
                "identity": identity_manager.get_identity(),
                **colors,
            }
        except Exception:
            msg = {"type": "connectivity_state", **status}

        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(msg)
            except Exception as exc:
                logger.debug("Connectivity listener skipped: %s", exc)

    def _loop(self) -> None:
        # Initial fast probe on start
        try:
            self.probe_now(force=True)
        except Exception:
            pass
        while not self._stop_event.is_set():
            self._stop_event.wait(self._poll_interval)
            if self._stop_event.is_set():
                break
            try:
                self.probe_now(force=True)
            except Exception as exc:
                logger.debug("Connectivity probe loop error: %s", exc)

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="jarvis-p16-connectivity", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            t = self._thread
            self._thread = None
        if t and t.is_alive():
            t.join(timeout=1.5)


connectivity_monitor = ConnectivityMonitor()
