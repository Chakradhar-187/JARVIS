"""
Phase 13 Change-Based Screen Observation Pipeline (Preparation for Phase 14).

Adapted in pure Python from Freefall's `FrameRing` + `96x60` perceptual diff gate
(Copyright (c) 2026 Freefall contributors, MIT License).
- Strictly opt-in and OFF by default until explicitly user-authorized.
- Reuses Phase 12 Win32 sensitive-window masking & title sanitization.
- Keeps at most 8 compact in-memory frames (~few MB RAM) with ZERO disk writes
  and ZERO automatic cloud transmission.
- Immediately disables and purges buffers on Emergency Stop or user revocation.
"""

from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Deque, Dict, List, Optional

import numpy as np

from ..security.gateway import security_gateway
from ..security.redaction import sanitize_window_title

logger = logging.getLogger("jarvis.phase13.observer")

THUMB_W = 96
THUMB_H = 60
DEFAULT_RING_SIZE = 8
DEFAULT_DIFF_THRESHOLD = 0.005  # 0.5% mean normalized pixel change


@dataclass
class ScreenChangeEvent:
    seq: int
    timestamp: float
    diff_ratio: float
    window_hwnd: int
    window_title: str
    window_process: str
    redacted_windows: List[str]
    reason: str


class ChangeBasedScreenObserver:
    """Lightweight, user-authorized change-gated screen observer feeding Phase 14."""

    def __init__(
        self,
        *,
        ring_size: int = DEFAULT_RING_SIZE,
        diff_threshold: float = DEFAULT_DIFF_THRESHOLD,
        min_interval_ms: int = 500,
    ) -> None:
        self._ring: Deque[Dict[str, Any]] = collections.deque(maxlen=max(2, min(16, ring_size)))
        self._events: Deque[ScreenChangeEvent] = collections.deque(maxlen=40)
        self._diff_threshold = max(0.001, float(diff_threshold))
        self._min_interval_sec = max(0.2, float(min_interval_ms) / 1000.0)
        self._lock = threading.RLock()
        self._authorized = False
        self._authorized_at: Optional[float] = None
        self._last_thumb: Optional[np.ndarray] = None
        self._last_hwnd = 0
        self._last_sample_ts = 0.0
        self._seq = 0
        self._subscribers: List[Callable[[ScreenChangeEvent], None]] = []
        self._skipped_unchanged = 0
        self._emitted_changes = 0
        security_gateway.register_cancel_hook("phase13_screen_observer", self._on_emergency_stop)

    def _on_emergency_stop(self) -> None:
        self.disable(reason="emergency_stop")

    def authorize(self, *, source: str = "user") -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "enabled": False, "error": "Emergency Stop is active."}
        with self._lock:
            self._authorized = True
            self._authorized_at = time.time()
            logger.info("ChangeBasedScreenObserver authorized by %s.", source)
            return {"success": True, **self.get_status()}

    def disable(self, *, reason: str = "user_revoked") -> Dict[str, Any]:
        with self._lock:
            self._authorized = False
            self._authorized_at = None
            self._ring.clear()
            self._last_thumb = None
            self._last_hwnd = 0
            logger.info("ChangeBasedScreenObserver disabled (%s); ring buffer cleared.", reason)
            return {"success": True, "reason": reason, **self.get_status()}

    def subscribe(self, fn: Callable[[ScreenChangeEvent], None]) -> None:
        with self._lock:
            if fn not in self._subscribers:
                self._subscribers.append(fn)

    @staticmethod
    def _to_thumbnail_gray(pil_img: Any) -> np.ndarray:
        thumb = pil_img.convert("L").resize((THUMB_W, THUMB_H))
        return np.asarray(thumb, dtype=np.float32) / 255.0

    def ingest_frame(
        self,
        pil_img: Any,
        *,
        hwnd: int = 0,
        title: str = "",
        process: str = "",
        redacted_windows: Optional[List[str]] = None,
        force: bool = False,
    ) -> Optional[ScreenChangeEvent]:
        """Compute lightweight 96x60 diff against previous frame; emit event only when changed."""
        if security_gateway.is_emergency_stopped():
            return None
        with self._lock:
            if not self._authorized:
                return None
            now = time.time()
            if not force and (now - self._last_sample_ts) < self._min_interval_sec:
                return None
            self._last_sample_ts = now
            thumb = self._to_thumbnail_gray(pil_img)
            if self._last_thumb is None or self._last_thumb.shape != thumb.shape:
                diff_ratio = 1.0
                reason = "initial_frame"
            else:
                diff_ratio = float(np.mean(np.abs(thumb - self._last_thumb)))
                if hwnd and self._last_hwnd and hwnd != self._last_hwnd:
                    reason = "window_switched"
                elif diff_ratio >= self._diff_threshold:
                    reason = "visual_change"
                else:
                    self._skipped_unchanged += 1
                    return None

            from ..phase4.screen.screen_service import screen_service

            self._seq += 1
            self._last_thumb = thumb
            self._last_hwnd = int(hwnd or 0)
            if screen_service._sensitive_window_match(title or "", process or ""):
                clean_title = "[REDACTED SENSITIVE WINDOW]"
            else:
                clean_title = sanitize_window_title(title or "Windows Desktop")
            ev = ScreenChangeEvent(
                seq=self._seq,
                timestamp=now,
                diff_ratio=round(diff_ratio, 5),
                window_hwnd=int(hwnd or 0),
                window_title=clean_title,
                window_process=str(process or "unknown"),
                redacted_windows=list(redacted_windows or []),
                reason=reason,
            )
            self._ring.append(
                {
                    "seq": ev.seq,
                    "timestamp": ev.timestamp,
                    "thumb_bytes": (thumb * 255.0).astype(np.uint8).tobytes(),
                    "meta": asdict(ev),
                }
            )
            self._events.append(ev)
            self._emitted_changes += 1
            subs = list(self._subscribers)

        for fn in subs:
            try:
                fn(ev)
            except Exception as exc:
                logger.debug("Screen observer subscriber error: %s", exc)
        return ev

    def sample_desktop_once(self, *, force: bool = False) -> Optional[Dict[str, Any]]:
        """Capture one masked desktop frame on demand (only when user-authorized) and run diff gate."""
        with self._lock:
            if not self._authorized:
                return None
        from ..phase4.screen.screen_service import screen_service

        win = screen_service._get_active_window_info()
        img = screen_service._grab_display_image()
        redacted = screen_service._redact_sensitive_windows(img)
        ev = self.ingest_frame(
            img,
            hwnd=int(win.get("hwnd") or 0),
            title=str(win.get("title") or ""),
            process=str(win.get("process") or ""),
            redacted_windows=redacted,
            force=force,
        )
        return asdict(ev) if ev else None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._authorized,
                "authorized_at": self._authorized_at,
                "ring_size": self._ring.maxlen,
                "buffered_frames": len(self._ring),
                "thumb_resolution": f"{THUMB_W}x{THUMB_H}",
                "diff_threshold": self._diff_threshold,
                "min_interval_ms": int(self._min_interval_sec * 1000),
                "emitted_changes": self._emitted_changes,
                "skipped_unchanged": self._skipped_unchanged,
                "approx_buffer_kb": round(len(self._ring) * THUMB_W * THUMB_H / 1024.0, 2),
                "recent_events": [asdict(e) for e in list(self._events)[-5:]],
                "phase14_ready": True,
                "cloud_streaming": False,
            }


screen_change_observer = ChangeBasedScreenObserver()
