"""
Phase 14 FrameRing & ChangeGate (Screen Observation & Post-Action Verification).

Adapts Freefall's `FrameRing(8)` + `96x60` perceptual diff gate (MIT License)
while reusing `phase13.change_observer.screen_change_observer` and `phase4.screen`
Win32 sensitive-window black-masking / title redaction.
- Zero unnecessary continuous capture loops or cloud uploads.
- Computes coarse bounding box of changed region for targeted UIA/OCR verification.
- Provides `verify_transition(before, after)` (`obs_after`) for post-action checks.
- Purges all in-memory thumbnail & image references immediately on Emergency Stop.
"""

from __future__ import annotations

import collections
import hashlib
import logging
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from ..phase13.change_observer import THUMB_H, THUMB_W, screen_change_observer
from ..security.gateway import security_gateway
from ..security.redaction import sanitize_window_title

logger = logging.getLogger("jarvis.phase14.change_gate")

DEFAULT_RING_MAXLEN = 8
DEFAULT_DIFF_THRESHOLD = 0.005  # 0.5% normalized mean absolute diff
CELL_CHANGE_THRESHOLD = 0.06


@dataclass
class FrameSnapshot:
    seq: int
    timestamp: float
    width: int
    height: int
    hwnd: int
    title: str
    process: str
    diff_ratio: float
    changed: bool
    reason: str
    region_box: Optional[Tuple[int, int, int, int]]  # (left, top, right, bottom) in screen px
    redacted_windows: List[str]
    thumb_hash: str
    thumb_gray: Optional[np.ndarray] = None  # kept compact (96x60 float32 ~23 KB)

    def to_meta(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("thumb_gray", None)
        return d


@dataclass
class TransitionReport:
    changed: bool
    hwnd_changed: bool
    title_changed: bool
    visual_diff: float
    region_box: Optional[Tuple[int, int, int, int]]
    window_before: str
    window_after: str
    hwnd_before: int
    hwnd_after: int
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _compute_change_bbox(
    prev_thumb: np.ndarray,
    curr_thumb: np.ndarray,
    screen_w: int,
    screen_h: int,
) -> Optional[Tuple[int, int, int, int]]:
    """Estimate screen-space bounding box of pixels that meaningfully changed."""
    diff = np.abs(curr_thumb - prev_thumb)
    ys, xs = np.where(diff >= CELL_CHANGE_THRESHOLD)
    if xs.size == 0 or ys.size == 0:
        return None
    sx = screen_w / float(THUMB_W)
    sy = screen_h / float(THUMB_H)
    left = max(0, int(np.min(xs) * sx))
    top = max(0, int(np.min(ys) * sy))
    right = min(screen_w, int((np.max(xs) + 1) * sx))
    bottom = min(screen_h, int((np.max(ys) + 1) * sy))
    return (left, top, right, bottom)


def _to_thumb(pil_img: Any) -> np.ndarray:
    return np.asarray(pil_img.convert("L").resize((THUMB_W, THUMB_H)), dtype=np.float32) / 255.0


def _thumb_digest(thumb: np.ndarray) -> str:
    return hashlib.sha256((thumb * 255.0).astype(np.uint8).tobytes()).hexdigest()[:12]


class ChangeGate:
    """Memory-bounded FrameRing(8) + 96x60 perceptual diff gate for Phase 14."""

    def __init__(
        self,
        *,
        ring_size: int = DEFAULT_RING_MAXLEN,
        diff_threshold: float = DEFAULT_DIFF_THRESHOLD,
    ) -> None:
        self._lock = threading.RLock()
        self._ring: Deque[FrameSnapshot] = collections.deque(maxlen=max(2, min(16, ring_size)))
        self._diff_threshold = max(0.001, float(diff_threshold))
        self._seq = 0
        self._captures = 0
        self._skipped_unchanged = 0
        self._changes_detected = 0
        self._last_verify: Optional[Dict[str, Any]] = None
        security_gateway.register_cancel_hook("phase14_change_gate", self.purge)

    def purge(self) -> None:
        """Clear all retained frame thumbnails immediately on E-STOP or shutdown."""
        with self._lock:
            self._ring.clear()
            self._last_verify = None
            logger.info("Phase 14 ChangeGate FrameRing purged.")

    def ingest_pil(
        self,
        pil_img: Any,
        *,
        hwnd: int = 0,
        title: str = "",
        process: str = "",
        redacted_windows: Optional[List[str]] = None,
        screen_size: Optional[Tuple[int, int]] = None,
        force: bool = False,
    ) -> FrameSnapshot:
        """Process an already-masked PIL image through the 96x60 diff gate."""
        from ..phase4.screen.screen_service import screen_service

        w, h = screen_size if screen_size else (int(pil_img.width), int(pil_img.height))
        thumb = _to_thumb(pil_img)
        digest = _thumb_digest(thumb)
        if screen_service._sensitive_window_match(title or "", process or ""):
            clean_title = "[REDACTED SENSITIVE WINDOW]"
        else:
            clean_title = sanitize_window_title(title or "Windows Desktop")
        now = time.time()

        with self._lock:
            self._captures += 1
            prev = self._ring[-1] if self._ring else None
            if prev is None or prev.thumb_gray is None or prev.thumb_gray.shape != thumb.shape:
                diff_ratio = 1.0
                changed = True
                reason = "initial_frame"
                bbox = (0, 0, w, h)
            else:
                diff_ratio = float(np.mean(np.abs(thumb - prev.thumb_gray)))
                bbox = _compute_change_bbox(prev.thumb_gray, thumb, w, h)
                if hwnd and prev.hwnd and hwnd != prev.hwnd:
                    changed = True
                    reason = "window_switched"
                elif diff_ratio >= self._diff_threshold or force:
                    changed = True
                    reason = "forced_capture" if (force and diff_ratio < self._diff_threshold) else "visual_change"
                else:
                    changed = False
                    reason = "unchanged"

            if changed:
                self._changes_detected += 1
            else:
                self._skipped_unchanged += 1

            self._seq += 1
            snap = FrameSnapshot(
                seq=self._seq,
                timestamp=now,
                width=w,
                height=h,
                hwnd=int(hwnd or 0),
                title=clean_title,
                process=str(process or "unknown"),
                diff_ratio=round(diff_ratio, 5),
                changed=changed,
                reason=reason,
                region_box=bbox,
                redacted_windows=list(redacted_windows or []),
                thumb_hash=digest,
                thumb_gray=thumb,
            )
            self._ring.append(snap)

        # Keep Phase 13 opt-in observer synchronized only if user explicitly enabled it.
        try:
            screen_change_observer.ingest_frame(
                pil_img,
                hwnd=snap.hwnd,
                title=title or "",
                process=snap.process,
                redacted_windows=snap.redacted_windows,
                force=force,
            )
        except Exception:
            pass

        return snap

    def capture(self, *, force: bool = False) -> Tuple[Optional[FrameSnapshot], Optional[Any]]:
        """Capture one masked desktop screenshot, run ChangeGate, return (snapshot, pil_image)."""
        if security_gateway.is_emergency_stopped():
            return None, None
        from ..phase4.screen.screen_service import screen_service

        win = screen_service._get_active_window_info()
        img = screen_service._grab_display_image()
        redacted = screen_service._redact_sensitive_windows(img)
        snap = self.ingest_pil(
            img,
            hwnd=int(win.get("hwnd") or 0),
            title=str(win.get("title") or ""),
            process=str(win.get("process") or ""),
            redacted_windows=redacted,
            screen_size=(int(img.width), int(img.height)),
            force=force,
        )
        return snap, img

    def verify_transition(
        self,
        before: FrameSnapshot,
        after: FrameSnapshot,
        *,
        min_diff: float = 0.004,
    ) -> TransitionReport:
        """Compare before/after snapshots to verify whether a desktop action took effect."""
        hwnd_changed = bool(before.hwnd and after.hwnd and before.hwnd != after.hwnd)
        title_changed = bool(before.title != after.title)
        bbox: Optional[Tuple[int, int, int, int]] = None
        if before.thumb_gray is not None and after.thumb_gray is not None and before.thumb_gray.shape == after.thumb_gray.shape:
            visual_diff = float(np.mean(np.abs(after.thumb_gray - before.thumb_gray)))
            bbox = _compute_change_bbox(before.thumb_gray, after.thumb_gray, after.width, after.height)
        else:
            visual_diff = 1.0 if (hwnd_changed or title_changed) else 0.0

        changed = bool(hwnd_changed or title_changed or visual_diff >= min_diff)
        if hwnd_changed:
            summary = f"Window switched: '{before.title[:36]}' -> '{after.title[:36]}' (diff={visual_diff:.4f})"
        elif title_changed:
            summary = f"Window title changed: '{before.title[:36]}' -> '{after.title[:36]}' (diff={visual_diff:.4f})"
        elif changed:
            box_txt = f" region={bbox}" if bbox else ""
            summary = f"Visual change verified (diff={visual_diff:.4f}{box_txt})"
        else:
            summary = f"No visible change detected (diff={visual_diff:.4f} < {min_diff})"

        report = TransitionReport(
            changed=changed,
            hwnd_changed=hwnd_changed,
            title_changed=title_changed,
            visual_diff=round(visual_diff, 5),
            region_box=bbox,
            window_before=before.title,
            window_after=after.title,
            hwnd_before=before.hwnd,
            hwnd_after=after.hwnd,
            summary=summary,
        )
        with self._lock:
            self._last_verify = report.to_dict()
        return report

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            approx_kb = round(len(self._ring) * THUMB_W * THUMB_H * 4 / 1024.0, 1)
            return {
                "ring_size": self._ring.maxlen,
                "buffered_frames": len(self._ring),
                "thumb_resolution": f"{THUMB_W}x{THUMB_H}",
                "diff_threshold": self._diff_threshold,
                "captures": self._captures,
                "changes_detected": self._changes_detected,
                "skipped_unchanged": self._skipped_unchanged,
                "approx_buffer_kb": approx_kb,
                "last_verify": self._last_verify,
                "observer_authorized": bool(screen_change_observer.get_status().get("enabled")),
                "cloud_streaming": False,
            }


change_gate = ChangeGate()
