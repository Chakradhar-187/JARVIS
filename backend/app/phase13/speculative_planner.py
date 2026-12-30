"""
Phase 13 Separated Speculative Planner, Decision Gate & Latency Telemetry.

Adapted in pure Python from Freefall's separated planner / lightweight decision model pattern
(Copyright (c) 2026 Freefall contributors, MIT License).
- Runs strictly READ-ONLY context pre-warming & intent classification on partial transcripts.
- HARD-BLOCKS all side-effecting desktop/browser/messaging/coding actions on incomplete speech.
- Deduplicates finalized utterances so reconnects or transcription corrections never double-execute.
"""

from __future__ import annotations

import collections
import hashlib
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

from .interruption import detect_interruption_intent

logger = logging.getLogger("jarvis.phase13.planner")

_SIDE_EFFECT_PATTERNS = re.compile(
    r"\b(?:send|message|msg|call|video\s+call|whatsapp|email\s+send|reply|delete|remove|clear|erase|"
    r"write|type|paste|save|close|quit|exit|kill|launch|open|start|build|create|install|run|lock|"
    r"shutdown|restart|brightness|volume|mute|unmute|set|increase|decrease|skip|forward|backward|"
    r"remind|schedule|click|scroll|upload|download|pampu|pettu|teeyyi|teruvu|veyyi|cheyi|rayi|save\s+cheyi)\b",
    re.IGNORECASE,
)

_READ_ONLY_INFO_PATTERNS = re.compile(
    r"\b(?:time|clock|samayam|date|day|weather|temperature|sky|rain|forecast|what|why|how|who|when|where|"
    r"explain|tell\s+me|describe|summarize|summary|compare|find|search|where\s+is|show|list|read|"
    r"unread|pdf|document|file|notes?|emails?|inbox|waqt|enduku|ela|entha|enti|cheppu)\b",
    re.IGNORECASE,
)

_INCOMPLETE_TRAILING = re.compile(
    r"(?:\b(?:and|or|to|for|with|in|on|at|from|the|a|an|my|of|into|about|like|then|but|if|when|please|"
    r"lo|ni|ki|tho|pai|daggara|cheppi|mari|inka|okkati|naa|naku)\s*|[,;:\-–—])$",
    re.IGNORECASE,
)


@dataclass
class SpeculativePlan:
    utterance_id: str
    revision: int
    text: str
    is_final: bool
    is_complete: bool
    is_interruption: bool
    interruption_kind: str
    intent_category: str  # interrupt | info_time_weather | document_qa | vision_query | side_effect_action | conversational | empty
    is_side_effecting: bool
    side_effect_blocked: bool
    likely_tools: List[str] = field(default_factory=list)
    prefetch_hints: List[str] = field(default_factory=list)
    warmed_context: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    created_at: float = field(default_factory=time.time)

    def to_public_dict(self) -> Dict[str, Any]:
        return asdict(self)


def is_utterance_syntactically_complete(text: str) -> bool:
    """Detect whether a transcript ends cleanly vs. trailing mid-clause."""
    t = (text or "").strip()
    if not t:
        return False
    if _INCOMPLETE_TRAILING.search(t):
        return False
    words = t.split()
    if len(words) == 1 and not detect_interruption_intent(t).get("is_interruption"):
        return len(t) >= 4
    return True


class UtteranceDedupGuard:
    """Prevents duplicate action execution across reconnects, retries, or corrected transcripts."""

    def __init__(self, ttl_sec: float = 20.0, max_entries: int = 128) -> None:
        self._ttl = ttl_sec
        self._max = max_entries
        self._lock = threading.Lock()
        self._seen_ids: Dict[str, float] = {}
        self._seen_hashes: Dict[str, Tuple[float, str]] = {}
        self.prevented_duplicates = 0

    @staticmethod
    def _norm_hash(text: str) -> str:
        norm = re.sub(r"[^a-z0-9\u0C00-\u0C7F]+", " ", (text or "").lower()).strip()
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]

    def _prune(self, now: float) -> None:
        cutoff = now - self._ttl
        for k in [k for k, ts in self._seen_ids.items() if ts < cutoff]:
            self._seen_ids.pop(k, None)
        for k in [k for k, (ts, _) in self._seen_hashes.items() if ts < cutoff]:
            self._seen_hashes.pop(k, None)
        while len(self._seen_ids) > self._max:
            self._seen_ids.pop(next(iter(self._seen_ids)))
        while len(self._seen_hashes) > self._max:
            self._seen_hashes.pop(next(iter(self._seen_hashes)))

    def claim(self, utterance_id: str, text: str) -> Tuple[bool, str]:
        """
        Attempt to claim execution rights for `(utterance_id, text)`.
        Returns `(allowed, reason)`. Only finalized, non-duplicate utterances are allowed.
        """
        now = time.time()
        clean_id = (utterance_id or "").strip()
        norm_h = self._norm_hash(text)
        with self._lock:
            self._prune(now)
            if clean_id and clean_id in self._seen_ids:
                self.prevented_duplicates += 1
                return False, "duplicate_utterance_id"
            prev = self._seen_hashes.get(norm_h)
            if prev is not None and (now - prev[0]) <= 3.5:
                self.prevented_duplicates += 1
                return False, "duplicate_transcript_window"
            if clean_id:
                self._seen_ids[clean_id] = now
            if norm_h:
                self._seen_hashes[norm_h] = (now, clean_id)
            return True, "claimed"


class LatencyMetricsTracker:
    """Thread-safe rolling speech-to-action telemetry for Phase 13 benchmarking."""

    def __init__(self, maxlen: int = 100) -> None:
        self._lock = threading.Lock()
        self.audio_end_to_partial_ms: Deque[float] = collections.deque(maxlen=maxlen)
        self.audio_end_to_final_stt_ms: Deque[float] = collections.deque(maxlen=maxlen)
        self.stt_to_action_ms: Deque[float] = collections.deque(maxlen=maxlen)
        self.speech_to_action_ms: Deque[float] = collections.deque(maxlen=maxlen)
        self.speculative_plans: int = 0
        self.speculative_hits: int = 0
        self.prevented_premature_actions: int = 0
        self.api_calls_saved: int = 0
        self.interruptions_handled: int = 0

    @staticmethod
    def _avg(buf: Deque[float]) -> float:
        return round(sum(buf) / len(buf), 1) if buf else 0.0

    def record_partial(self, latency_ms: float) -> None:
        with self._lock:
            self.audio_end_to_partial_ms.append(round(max(0.0, latency_ms), 1))

    def record_turn(
        self,
        *,
        stt_ms: float,
        action_ms: float,
        total_ms: float,
        speculative_hit: bool = False,
    ) -> None:
        with self._lock:
            self.audio_end_to_final_stt_ms.append(round(max(0.0, stt_ms), 1))
            self.stt_to_action_ms.append(round(max(0.0, action_ms), 1))
            self.speech_to_action_ms.append(round(max(0.0, total_ms), 1))
            if speculative_hit:
                self.speculative_hits += 1

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "samples": len(self.speech_to_action_ms),
                "avg_partial_stt_ms": self._avg(self.audio_end_to_partial_ms),
                "avg_final_stt_ms": self._avg(self.audio_end_to_final_stt_ms),
                "avg_stt_to_action_ms": self._avg(self.stt_to_action_ms),
                "avg_speech_to_action_ms": self._avg(self.speech_to_action_ms),
                "speculative_plans": self.speculative_plans,
                "speculative_hits": self.speculative_hits,
                "prevented_premature_actions": self.prevented_premature_actions,
                "api_calls_saved": self.api_calls_saved,
                "interruptions_handled": self.interruptions_handled,
            }


class SpeculativePlanner:
    """
    Lightweight zero-token planner that interprets partial transcripts safely,
    warms read-only context metadata, and strictly blocks side effects until finalization.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._warm_cache: Dict[str, Tuple[float, SpeculativePlan]] = {}
        self.dedup = UtteranceDedupGuard()
        self.metrics = LatencyMetricsTracker()

    def plan(
        self,
        text: str,
        *,
        utterance_id: str,
        revision: int = 1,
        is_final: bool = False,
        is_busy: bool = False,
        warm_read_only: bool = True,
    ) -> SpeculativePlan:
        raw = (text or "").strip()
        if not raw:
            return SpeculativePlan(
                utterance_id=utterance_id,
                revision=revision,
                text="",
                is_final=is_final,
                is_complete=False,
                is_interruption=False,
                interruption_kind="none",
                intent_category="empty",
                is_side_effecting=False,
                side_effect_blocked=False,
                confidence=0.0,
            )

        intr = detect_interruption_intent(raw, is_busy=is_busy)
        if intr["is_interruption"]:
            plan = SpeculativePlan(
                utterance_id=utterance_id,
                revision=revision,
                text=raw,
                is_final=is_final,
                is_complete=True,
                is_interruption=True,
                interruption_kind=intr["kind"],
                intent_category="interrupt",
                is_side_effecting=False,
                side_effect_blocked=False,
                likely_tools=["interrupt_active_turn"],
                confidence=intr["confidence"],
            )
            return plan

        complete = is_utterance_syntactically_complete(raw)
        has_side_effect = bool(_SIDE_EFFECT_PATTERNS.search(raw))
        has_info = bool(_READ_ONLY_INFO_PATTERNS.search(raw))
        low = raw.lower()

        likely_tools: List[str] = []
        prefetch_hints: List[str] = []
        category = "conversational"
        confidence = 0.55

        if re.search(r"\b(pdf|document|attached\s+file|page\s+\d+|summarize|compare)\b", low):
            category = "document_qa"
            likely_tools.append("document_qa_or_action")
            prefetch_hints.append("active_docs_meta")
            confidence = 0.84
        elif re.search(r"\b(weather|temperature|sky|rain|time|clock|samayam|forecast)\b", low):
            category = "info_time_weather"
            likely_tools.append("calculate_or_weather_or_time")
            prefetch_hints.append("weather_city_cache")
            confidence = 0.88
            has_side_effect = False
        elif re.search(r"\b(see\s+my\s+screen|on\s+my\s+screen|camera|am\s+i\s+holding|behind\s+me)\b", low):
            category = "vision_query"
            likely_tools.append("screen_or_camera_vision")
            prefetch_hints.append("vision_hint_only_no_capture")
            confidence = 0.82
            has_side_effect = False
        elif has_side_effect:
            category = "side_effect_action"
            if "whatsapp" in low or "message" in low or "pampu" in low:
                likely_tools.append("whatsapp_control")
            if "notepad" in low or "write" in low or "rayi" in low:
                likely_tools.append("notepad_control")
            if "chrome" in low or "youtube" in low or "browser" in low:
                likely_tools.append("browser_or_youtube_control")
            if "build" in low or "create" in low or "fastapi" in low or "react" in low:
                likely_tools.append("phase6_engineering_agent")
            if "lock" in low:
                likely_tools.append("system_lock")
            confidence = 0.78
        elif has_info:
            category = "conversational"
            prefetch_hints.append("memory_rag_meta")
            confidence = 0.72

        # CRITICAL SAFETY RULE: never execute side effects on partial/incomplete speech!
        side_effect_blocked = bool(has_side_effect and (not is_final or not complete))
        if side_effect_blocked:
            with self.metrics._lock:
                self.metrics.prevented_premature_actions += 1

        warmed: Dict[str, Any] = {}
        if warm_read_only and not is_final:
            warmed = self._warm_read_only_context(raw, prefetch_hints)
            with self.metrics._lock:
                self.metrics.speculative_plans += 1

        plan = SpeculativePlan(
            utterance_id=utterance_id,
            revision=revision,
            text=raw,
            is_final=is_final,
            is_complete=complete,
            is_interruption=False,
            interruption_kind="none",
            intent_category=category,
            is_side_effecting=has_side_effect,
            side_effect_blocked=side_effect_blocked,
            likely_tools=likely_tools,
            prefetch_hints=prefetch_hints,
            warmed_context=warmed,
            confidence=confidence,
        )
        with self._lock:
            self._warm_cache[utterance_id] = (time.time(), plan)
            # Bound cache to last 24 utterances
            if len(self._warm_cache) > 24:
                oldest = min(self._warm_cache.items(), key=lambda kv: kv[1][0])[0]
                self._warm_cache.pop(oldest, None)
        return plan

    @staticmethod
    def _warm_read_only_context(text: str, hints: List[str]) -> Dict[str, Any]:
        """Strictly read-only metadata prefetch; zero writes, zero device actions, zero unapproved capture."""
        warmed: Dict[str, Any] = {}
        try:
            if "active_docs_meta" in hints:
                from ..phase12.document_intelligence import document_intelligence

                docs = document_intelligence.list_documents(active_only=True)
                warmed["active_doc_count"] = len(docs)
                warmed["active_doc_ids"] = [d["doc_id"] for d in docs[:6]]
            if "memory_rag_meta" in hints:
                from ..phase8.memory_rag import memory_rag

                hits = memory_rag.memory.search(text[:60], limit=3)
                warmed["memory_hit_count"] = len(hits)
            if "weather_city_cache" in hints:
                from ..config import settings

                warmed["default_city"] = settings.DEFAULT_WEATHER_CITY
            if "vision_hint_only_no_capture" in hints:
                warmed["vision_capture_deferred_until_final"] = True
        except Exception as exc:
            logger.debug("Read-only speculative warm skipped: %s", exc)
        return warmed

    def get_warm_plan(self, utterance_id: str) -> Optional[SpeculativePlan]:
        with self._lock:
            item = self._warm_cache.get(utterance_id)
            if item and (time.time() - item[0]) <= 30.0:
                return item[1]
        return None


speculative_planner = SpeculativePlanner()
