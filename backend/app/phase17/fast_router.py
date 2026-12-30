"""
Phase 17 Fast Command Execution Router (Zero-LLM High-Confidence Micro-Router).

Handles simple, unambiguous, low-risk desktop actions across English, Telugu, and
mixed Telugu-English (Tenglish) in <5-150ms WITHOUT unnecessary cloud/local LLM calls:
  - Time & Date checks
  - Speaker volume (get, set %, up/down, mute/unmute)
  - Screen brightness (get, set %, up/down)
  - Media controls (pause, resume, next, previous, skip ad, seek fwd/back)
  - Launching known installed desktop applications (cached alias lookup)

Design guarantees:
  - NEVER restricts users to rigid memorized strings — uses semantic cue scoring
  - Strict guardrails: compound commands, questions ("why/how/explain"), code/PDF/dev
    requests, and low-confidence (< 0.85) utterances ALWAYS fall straight through to
    the existing Phase 12 semantic AI pipeline!
  - Every executed action still enforces Phase 5 SecurityGateway, Emergency Stop,
    and AuditLogger.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..automation.app_registry import app_registry
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.types import SecurityEventType

logger = logging.getLogger("jarvis.phase17.fast_router")

CONFIDENCE_THRESHOLD = 0.85

# Reject compound multi-step commands, explanations, coding/PDF/research asks
_COMPOUND_RE = re.compile(
    r"(?:\b(?:and\s+then|then|after\s+that|also|plus|mariyu|taruvatha|tarvatha|మరియు|తర్వాత)\b|[,;]\s*(?:open|close|play|set|write|send|search|pause|mute|dim|brighten))",
    re.IGNORECASE,
)
_COMPLEX_OR_QUESTION_RE = re.compile(
    r"\b(?:why|explain|how\s+does|how\s+to|difference|compare|joke|story|poem|riddle|about|meaning|history|write|code|program|script|debug|build|create|website|app\s+using|pdf|document|email|gmail|whatsapp|message|call|research|remember|remind|schedule|delete|remove|uninstall|terminal|powershell|cmd|python|react|node|sql)\b",
    re.IGNORECASE,
)

# Semantic cue sets (English-only Phase 22 — zero exact-phrase lock-in)
_TIME_CUES = re.compile(r"\b(?:time|clock|o'?clock)\b", re.IGNORECASE)
_TIME_ASK_CUES = re.compile(r"\b(?:what|tell|show|check|give|read|now|current|right\s+now)\b", re.IGNORECASE)
_DATE_CUES = re.compile(r"\b(?:date|today|day\s+is\s+it|day\s+today)\b", re.IGNORECASE)

_VOL_DOMAIN_RE = re.compile(r"\b(?:volume|sound|audio|speaker|speakers|loudness|loud|quiet|louder|quieter|mute|unmute|vol)\b", re.IGNORECASE)
_BRI_DOMAIN_RE = re.compile(r"\b(?:brightness|bright|brighten|dim|dimmer|dark|darker|backlight|display\s+light|screen\s+light)\b", re.IGNORECASE)
_MEDIA_DOMAIN_RE = re.compile(r"\b(?:song|music|video|track|playback|youtube|media|ad|add|ads|advertisement|commercial)\b", re.IGNORECASE)

_CHECK_RE = re.compile(r"\b(?:what|how|check|get|current|level|status|tell|read)\b", re.IGNORECASE)
_UP_RE = re.compile(r"\b(?:up|increase|raise|boost|higher|louder|brighter|brighten|turn\s+up|more)\b", re.IGNORECASE)
_DOWN_RE = re.compile(r"\b(?:down|decrease|lower|reduce|dim|dimmer|darker|quieter|softer|turn\s+down|less)\b", re.IGNORECASE)
_MUTE_RE = re.compile(r"\b(?:mute|silent|silence\s+sound)\b", re.IGNORECASE)
_UNMUTE_RE = re.compile(r"\b(?:unmute|restore\s+sound|sound\s+back)\b", re.IGNORECASE)

_PAUSE_RE = re.compile(r"\b(?:pause|stop|hold|freeze)\b", re.IGNORECASE)
_RESUME_RE = re.compile(r"\b(?:resume|unpause|continue|start\s+again|play\s+again|keep\s+playing|play\s+the\s+(?:song|video|music))\b", re.IGNORECASE)
_NEXT_RE = re.compile(r"\b(?:next|skip\s+(?:song|track|video)|another\s+song)\b", re.IGNORECASE)
_PREV_RE = re.compile(r"\b(?:previous|prev|last\s+(?:song|track|video))\b", re.IGNORECASE)
_SKIP_AD_RE = re.compile(r"\bskip\s+(?:the\s+|this\s+|youtube\s+)?(?:ads?|adds?|advertisements?|commercials?)\b", re.IGNORECASE)

_OPEN_APP_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+|hey\s+(?:jarvis|ultron)[,\s]+)*(?:open|launch|start|run|bring\s+up|pop\s+open)\s+(?:the\s+|my\s+)?([a-z0-9][a-z0-9\s\.\-\+]{1,32}?)(?:\s+app|\s+please|\s+for\s+me)?\s*$",
    re.IGNORECASE,
)
_OPEN_APP_TE_RE = re.compile(r"^\b__DISABLED_PHASE22_ENGLISH_ONLY__\b$")

# Never treat website/generic phrasing as bare local app without checking registry
_NON_APP_SKIP = {
    "it", "that", "this", "file", "folder", "email", "mail", "tab", "new tab",
    "website", "page", "link", "url", "window", "camera", "whatsapp", "gmail",
    "youtube", "facebook", "instagram", "reddit", "twitter", "google", "github",
    "my", "the", "a", "an",
}

_PCT_RE = re.compile(r"\b(\d{1,3})\s*(?:%|percent|per\s*cent)?\b")


def _extract_number(tl: str) -> Tuple[Optional[int], bool]:
    """Return (number_0_100, is_relative_by)."""
    by_m = re.search(r"\bby\s+(\d{1,3})\s*(?:%|percent)?\b", tl)
    if by_m:
        return int(by_m.group(1)), True
    to_m = re.search(r"(?:\bto|\bat|=|\bkeep|\bset)\s+(?:(?:my|the)\s+)?(?:\w+\s+){0,2}(\d{1,3})\s*(?:%|percent)?\b", tl)
    if to_m:
        val = int(to_m.group(1))
        if 0 <= val <= 100:
            return val, False
    pct_m = re.findall(r"\b(\d{1,3})\s*(?:%|percent)\b", tl)
    if pct_m:
        val = int(pct_m[-1])
        if 0 <= val <= 100:
            return val, False
    bare_m = re.search(r"\b(?:volume|brightness|sound|velugu)\s+(\d{1,3})\b", tl)
    if bare_m:
        val = int(bare_m.group(1))
        if 0 <= val <= 100:
            return val, False
    return None, False


class FastCommandRouter:
    """Zero-LLM confidence-scored micro-router for instant everyday desktop commands."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0
        self._latencies_ms: List[float] = []
        self._app_cache_ts = 0.0
        self._app_cache: Dict[str, Any] = {}

    def _record_hit(self, ms: float) -> None:
        with self._lock:
            self._hits += 1
            self._latencies_ms.append(round(ms, 2))
            if len(self._latencies_ms) > 200:
                self._latencies_ms = self._latencies_ms[-200:]

    def _record_miss(self) -> None:
        with self._lock:
            self._misses += 1

    def _lookup_cached_app(self, query: str) -> Optional[Any]:
        q = (query or "").strip().lower()
        if not q or q in _NON_APP_SKIP:
            return None
        now = time.time()
        with self._lock:
            if (now - self._app_cache_ts) > 120.0:
                self._app_cache.clear()
                self._app_cache_ts = now
            if q in self._app_cache:
                return self._app_cache[q]
        matches = app_registry.find_app(q)
        rec = matches[0] if matches else None
        with self._lock:
            self._app_cache[q] = rec
        return rec

    def classify(self, text: str) -> Tuple[Optional[str], float, Dict[str, Any]]:
        """
        Return (intent_name, confidence_0_to_1, params) WITHOUT executing side effects.
        Returns (None, <0.85, {}) when ambiguous or complex so AI pipeline takes over.
        """
        raw = (text or "").strip()
        if not raw or len(raw) > 110:
            return None, 0.0, {}
        tl = raw.lower()

        # Hard fall-through guards: compound, complex, coding, PDF, or messaging prompts
        if _COMPOUND_RE.search(tl) or _COMPLEX_OR_QUESTION_RE.search(tl):
            return None, 0.0, {}

        # Skip if referencing a remote city/timezone ("time in Tokyo")
        if re.search(r"\b(?:in|at)\s+(?!telugu\b|english\b|hindi\b)[a-z]{3,}\b", tl) and _TIME_CUES.search(tl):
            return None, 0.0, {}

        # 1. Time check (EN / Telugu / Tenglish)
        if _TIME_CUES.search(raw) and _TIME_ASK_CUES.search(raw) and not _VOL_DOMAIN_RE.search(raw) and not _BRI_DOMAIN_RE.search(raw):
            return "current_time", 0.96, {}

        # 2. Date check (EN / Telugu / Tenglish)
        if _DATE_CUES.search(raw) and _TIME_ASK_CUES.search(raw):
            return "current_date", 0.95, {}

        # 3. Speaker volume (EN / Telugu / Tenglish)
        if _VOL_DOMAIN_RE.search(raw) and "youtube" not in tl:
            if _UNMUTE_RE.search(raw):
                return "volume_unmute", 0.97, {}
            if _MUTE_RE.search(raw):
                return "volume_mute", 0.97, {}
            num, is_rel = _extract_number(tl)
            if _CHECK_RE.search(raw) and num is None and not _UP_RE.search(raw) and not _DOWN_RE.search(raw):
                return "volume_get", 0.93, {}
            if num is not None and not is_rel and not _UP_RE.search(raw) and not _DOWN_RE.search(raw):
                return "volume_set", 0.96, {"level": num}
            if _UP_RE.search(raw):
                return "volume_adjust", 0.92, {"delta": abs(num) if (num and is_rel) else 10}
            if _DOWN_RE.search(raw):
                return "volume_adjust", 0.92, {"delta": -(abs(num) if (num and is_rel) else 10)}
            if num is not None:
                return "volume_set", 0.90, {"level": num}

        # 4. Screen brightness (EN / Telugu / Tenglish)
        if _BRI_DOMAIN_RE.search(raw):
            num, is_rel = _extract_number(tl)
            if _CHECK_RE.search(raw) and num is None and not _UP_RE.search(raw) and not _DOWN_RE.search(raw):
                return "brightness_get", 0.93, {}
            if num is not None and not is_rel and not _UP_RE.search(raw) and not _DOWN_RE.search(raw):
                return "brightness_set", 0.96, {"level": num}
            if _UP_RE.search(raw):
                return "brightness_adjust", 0.92, {"delta": abs(num) if (num and is_rel) else 15}
            if _DOWN_RE.search(raw):
                return "brightness_adjust", 0.92, {"delta": -(abs(num) if (num and is_rel) else 15)}
            if num is not None:
                return "brightness_set", 0.90, {"level": num}

        # 5. Media playback (EN / Telugu / Tenglish)
        if _SKIP_AD_RE.search(raw):
            return "media_skip_ad", 0.98, {}
        if _MEDIA_DOMAIN_RE.search(raw):
            if _PAUSE_RE.search(raw) and not re.search(r"\b(?:open|launch|close)\b", tl):
                return "media_pause", 0.93, {}
            if _RESUME_RE.search(raw):
                return "media_resume", 0.92, {}
            if _NEXT_RE.search(raw):
                return "media_next", 0.92, {}
            if _PREV_RE.search(raw):
                return "media_prev", 0.92, {}

        # 6. Open installed desktop app (only high-confidence known AppRegistry match!)
        app_m = _OPEN_APP_TE_RE.match(raw) or _OPEN_APP_RE.match(raw)
        if app_m:
            app_name = app_m.group(1).strip().lower()
            if app_name not in _NON_APP_SKIP and len(app_name) >= 2:
                rec = self._lookup_cached_app(app_name)
                if rec is not None:
                    return "open_app", 0.91, {"query": app_name, "app_name": getattr(rec, "name", app_name), "record": rec}

        return None, 0.0, {}

    def try_execute(self, text: str, *, source: str = "fast_router") -> Optional[Dict[str, Any]]:
        """Execute high-confidence simple commands directly without calling any LLM."""
        t0 = time.perf_counter()
        intent, conf, params = self.classify(text)
        if not intent or conf < CONFIDENCE_THRESHOLD:
            self._record_miss()
            return None

        # Always enforce Emergency Stop & SecurityGateway
        if security_gateway.is_emergency_stopped():
            return {
                "handled": True,
                "blocked": True,
                "action": "security_blocked",
                "success": False,
                "speech_response": "Blocked: Emergency Stop is active, sir.",
            }
        gw_action = {
            "current_time": "current_time",
            "current_date": "current_time",
            "volume_get": "volume_control",
            "volume_set": "volume_control",
            "volume_adjust": "volume_control",
            "volume_mute": "volume_control",
            "volume_unmute": "volume_control",
            "brightness_get": "brightness_control",
            "brightness_set": "brightness_control",
            "brightness_adjust": "brightness_control",
            "media_pause": "youtube_control",
            "media_resume": "youtube_control",
            "media_next": "youtube_control",
            "media_prev": "youtube_control",
            "media_skip_ad": "youtube_skip_ad",
            "open_app": "launch_app",
        }.get(intent, "ui_automation")

        dec = security_gateway.check_action(gw_action, {"text": text, "intent": intent}, source=source)
        if not dec.allowed:
            return {
                "handled": True,
                "blocked": True,
                "action": "security_blocked",
                "success": False,
                "speech_response": dec.reason or "Action blocked by security policy.",
            }

        res: Dict[str, Any]
        if intent == "current_time":
            now = datetime.now()
            res = {
                "handled": True,
                "action": "current_time",
                "success": True,
                "speech_response": f"It is {now.strftime('%I:%M %p')}, sir.",
            }
        elif intent == "current_date":
            now = datetime.now()
            res = {
                "handled": True,
                "action": "current_date",
                "success": True,
                "speech_response": f"Today is {now.strftime('%A, %B %d, %Y')}, sir.",
            }
        elif intent.startswith("volume_"):
            from ..automation.volume_control import volume_controller

            if intent == "volume_get":
                cur_v = volume_controller.get_volume()
                muted = volume_controller.is_muted()
                if cur_v is None:
                    res = {"handled": True, "action": "get_volume", "success": False, "speech_response": "Could not read speaker volume, sir."}
                else:
                    m_txt = " (muted)" if muted else ""
                    res = {"handled": True, "action": "get_volume", "success": True, "level": cur_v, "speech_response": f"Speaker volume is at {cur_v} percent{m_txt}, sir."}
            elif intent == "volume_mute":
                res = volume_controller.set_mute(True)
            elif intent == "volume_unmute":
                res = volume_controller.set_mute(False)
            elif intent == "volume_set":
                res = volume_controller.set_volume(int(params["level"]))
            else:
                res = volume_controller.adjust_volume(int(params["delta"]))
        elif intent.startswith("brightness_"):
            from ..automation.brightness_control import brightness_controller

            if intent == "brightness_get":
                cur_b = brightness_controller.get_brightness()
                if cur_b is None:
                    res = {"handled": True, "action": "get_brightness", "success": False, "speech_response": "Could not read display brightness, sir."}
                else:
                    res = {"handled": True, "action": "get_brightness", "success": True, "level": cur_b, "speech_response": f"Screen brightness is currently at {cur_b} percent, sir."}
            elif intent == "brightness_set":
                res = brightness_controller.set_brightness(int(params["level"]))
            else:
                cur_b = brightness_controller.get_brightness()
                target = max(0, min(100, (cur_b if cur_b is not None else 50) + int(params["delta"])))
                res = brightness_controller.set_brightness(target)
        elif intent.startswith("media_"):
            from ..automation.youtube_music import youtube_music_manager

            if intent == "media_pause":
                res = youtube_music_manager.pause()
            elif intent == "media_resume":
                res = youtube_music_manager.resume()
            elif intent == "media_next":
                res = youtube_music_manager.next_track()
            elif intent == "media_prev":
                res = youtube_music_manager.prev_track()
            else:
                res = youtube_music_manager.skip_ad()
        elif intent == "open_app":
            rec = params["record"]
            app_label = params["app_name"]
            launch_key = getattr(rec, "app_id", None) or getattr(rec, "name", None) or params["query"]
            ok = app_registry.launch(str(launch_key))
            ok_flag = bool(ok.get("success", True)) if isinstance(ok, dict) else bool(ok)
            res = {
                "handled": True,
                "action": "open_app",
                "success": ok_flag,
                "app": app_label,
                "speech_response": f"Opening {app_label}, sir." if ok_flag else f"Could not launch {app_label}, sir.",
            }
        else:
            self._record_miss()
            return None

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._record_hit(elapsed_ms)
        try:
            audit_logger.log_event(
                SecurityEventType.TOOL_EXECUTED,
                source=source,
                action=str(res.get("action") or intent),
                status="success" if res.get("success", True) else "failed",
                content_preview=f"fast_router conf={conf:.2f} {elapsed_ms}ms",
                action_taken="fast_executed",
            )
        except Exception:
            pass
        return {
            **res,
            "fast_path": True,
            "confidence": conf,
            "latency_ms": elapsed_ms,
            "provider": "phase17_fast_router",
        }

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            lats = list(self._latencies_ms)
            hits = self._hits
            misses = self._misses
        total = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "hit_rate": round(hits / total, 3) if total else 0.0,
            "avg_latency_ms": round(sum(lats) / len(lats), 2) if lats else 0.0,
            "max_latency_ms": max(lats) if lats else 0.0,
            "threshold": CONFIDENCE_THRESHOLD,
        }


fast_command_router = FastCommandRouter()
