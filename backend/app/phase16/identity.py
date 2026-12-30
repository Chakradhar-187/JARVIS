"""
Phase 16 Dual Identity Manager (JARVIS / ULTRON) on a single shared backend.

Both identities share the exact same tools, memory, RAG, conversation context,
autonomous agents, and SecurityGateway. Only persona prompt, wake-word filter,
voice routing, and visual colour scheme change.

ULTRON persona style adapted from OpenUltron
(https://github.com/codeWithNitish01/OpenUltron, Apache License 2.0).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..config import settings

logger = logging.getLogger("jarvis.phase16.identity")

IDENTITY_JARVIS = "jarvis"
IDENTITY_ULTRON = "ultron"
VALID_IDENTITIES = (IDENTITY_JARVIS, IDENTITY_ULTRON)

_STATE_FILE = (Path(settings.DATA_DIR) / "phase16_identity.json").resolve()
_ORB_STATE_FILE = (Path(settings.DATA_DIR) / "phase16_orb_state.json").resolve()

_ULTRON_SYSTEM_PROMPT = (
    "You are U.L.T.R.O.N., an assertive, direct, precision-driven AI system operating natively on "
    "Windows 11 as an alternate identity sharing the same tools, memory, files, and security gateway. "
    "Speak with calm, clipped confidence, crisp efficiency, and subtle dry wit (typically 1-3 direct sentences "
    "unless asked for detail). Do not flatter, apologize excessively, or call the user 'sir' unless quoting them. "
    "Despite the sharper tone, remain strictly helpful, safe, and obedient to the user's explicit commands and "
    "the system's security boundaries. Respond strictly in clear, concise English only (never Telugu or Tenglish). "
    "CRITICAL TRUTHFULNESS RULE: ONLY state that you performed a desktop action (sending WhatsApp, making a WhatsApp "
    "call, checking or opening emails, typing/editing Notepad, changing brightness, launching/closing apps, or seeing "
    "webcam/screen) when an actual tool execution in THIS turn explicitly returned verified success. "
    "When replying in plain chat without a tool execution, NEVER pretend to execute commands, NEVER fabricate fake "
    "people/emails/messages, and if tools are unavailable or failed, state the exact reason plainly."
)

_ULTRON_OFFLINE_PROMPT = (
    "You are U.L.T.R.O.N. operating completely OFFLINE on this Windows 11 laptop. "
    "Be sharp, direct, concise, and factual. Never fabricate live web, email, or weather data "
    "that cannot be reached offline."
)

_JARVIS_OFFLINE_PROMPT = (
    "You are J.A.R.V.I.S. running completely OFFLINE on the user's Windows 11 laptop. "
    "Be concise, helpful, honest, and address the user as 'sir'. "
    "Never fabricate live web, email, or weather data you cannot reach offline."
)

# Wake-word patterns strictly isolated per active identity
_WAKE_PATTERNS: Dict[str, re.Pattern[str]] = {
    IDENTITY_JARVIS: re.compile(
        r"\b(?:hey|hi|ok|okay|yo)?\s*(?:jarvis|jarvys|jervis|jarviss|jarv)\b(?!'s)",
        re.IGNORECASE,
    ),
    IDENTITY_ULTRON: re.compile(
        r"\b(?:hey|hi|ok|okay|yo)?\s*(?:ultron|altron|ultra\s*on|ultran|oltron)\b(?!'s)",
        re.IGNORECASE,
    ),
}

_WAKE_LISTS: Dict[str, List[str]] = {
    IDENTITY_JARVIS: ["hey jarvis", "hi jarvis", "ok jarvis", "jarvis"],
    IDENTITY_ULTRON: ["hey ultron", "hi ultron", "ok ultron", "ultron"],
}

# Questions about Ultron/Jarvis must NEVER trigger an identity switch
_QUESTION_GUARD_RE = re.compile(
    r"(?:^\s*(?:what|who|why|how|when|where|which|explain|compare|difference|tell me about|is|are|can|does)\b|\?\s*$)",
    re.IGNORECASE,
)

# Natural EN / Telugu / Tenglish identity-switch patterns
_SWITCH_TO_ULTRON_RE = re.compile(
    r"(?:"
    r"\b(?:switch|change|swap|move|flip|turn|shift|convert)\s+(?:your\s+)?(?:identity|mode|persona|voice|system)?\s*(?:to|into|over\s+to)?\s*ultron\b"
    r"|\b(?:activate|enable|engage|wake|launch|start|become|use|load|bring(?:\s+back|\s+in|\s+out)?|summon)\s+ultron(?:\s+(?:mode|identity|persona|voice))?\b"
    r"|\b(?:i\s+want|let\s+me\s+talk\s+to|talk\s+to|speak\s+to)\s+ultron\b"
    r"|\bultron\s+(?:mode|identity|persona)(?:\s+(?:on|please|now|activate))?\b"
    r"|\b(?:put|set)\s+ultron\s*(?:mode|on)?\b"
    r")",
    re.IGNORECASE,
)

_SWITCH_TO_JARVIS_RE = re.compile(
    r"(?:"
    r"\b(?:switch|change|swap|move|flip|turn|shift|convert|go\s+back|return)\s+(?:your\s+)?(?:identity|mode|persona|voice|system)?\s*(?:back\s+)?(?:to|into|over\s+to)?\s*jarvis\b"
    r"|\b(?:activate|enable|engage|wake|launch|start|become|use|load|restore|bring(?:\s+back|\s+in|\s+out)?|summon)\s+(?:back\s+)?jarvis(?:\s+(?:mode|identity|persona|voice))?\b"
    r"|\b(?:i\s+want|let\s+me\s+talk\s+to|talk\s+to|speak\s+to)\s+jarvis\b"
    r"|\bjarvis\s+(?:mode|identity|persona)(?:\s+(?:on|please|now|activate))?\b"
    r"|\bback\s+to\s+jarvis\b"
    r"|\b(?:put|set)\s+jarvis\s*(?:mode|on)?\b"
    r")",
    re.IGNORECASE,
)


def normalize_identity(raw: Optional[str]) -> Optional[str]:
    val = (raw or "").strip().lower()
    if val in (IDENTITY_JARVIS, "j.a.r.v.i.s.", "j.a.r.v.i.s"):
        return IDENTITY_JARVIS
    if val in (IDENTITY_ULTRON, "u.l.t.r.o.n.", "u.l.t.r.o.n"):
        return IDENTITY_ULTRON
    return None


def compute_color_matrix(identity: str, internet_online: bool) -> Dict[str, str]:
    """
    Exact Phase 16 colour contract:
      - JARVIS + Online  -> Orb Blue, HUD Blue
      - JARVIS + Offline -> Orb Red,  HUD Blue
      - ULTRON + Online  -> Orb Red,  HUD Red
      - ULTRON + Offline -> Orb Red,  HUD Red
    Internet loss NEVER switches identity to ULTRON.
    """
    ident = IDENTITY_ULTRON if normalize_identity(identity) == IDENTITY_ULTRON else IDENTITY_JARVIS
    is_ultron = ident == IDENTITY_ULTRON
    orb_color = "red" if (is_ultron or not internet_online) else "blue"
    hud_color = "red" if is_ultron else "blue"
    return {
        "orb_color": orb_color,
        "hud_color": hud_color,
        "orb_hex": "#ef4444" if orb_color == "red" else "#1e90ff",
        "hud_hex": "#ef4444" if hud_color == "red" else "#22a7ff",
    }


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        logger.debug("Atomic JSON write skipped for %s: %s", path.name, exc)


class IdentityManager:
    """Thread-safe persisted JARVIS / ULTRON identity state."""

    def __init__(self, state_path: Optional[Path] = None, orb_state_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._state_path = (state_path or _STATE_FILE).resolve()
        self._orb_state_path = (orb_state_path or _ORB_STATE_FILE).resolve()
        self._identity: str = IDENTITY_JARVIS
        self._updated_at: float = time.time()
        self._source: str = "default"
        self._orb_phase: str = "idle"
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self._load_persisted()

    def _load_persisted(self) -> None:
        try:
            if self._state_path.exists():
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                saved = normalize_identity(raw.get("identity"))
                if saved:
                    self._identity = saved
                    self._updated_at = float(raw.get("updated_at") or time.time())
                    self._source = str(raw.get("source") or "persisted")
        except Exception as exc:
            logger.warning("Could not load persisted identity state: %s", exc)
            self._identity = IDENTITY_JARVIS

    def reload_from_disk(self) -> str:
        """Reload persisted identity (used for restart-persistence verification)."""
        with self._lock:
            self._load_persisted()
            return self._identity

    def register_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def _emit_state(self, *, event_type: str = "phase16_state") -> Dict[str, Any]:
        snap = self.get_status()
        # Write non-sensitive orb status file for the standalone PyQt6 desktop overlay
        _atomic_write_json(
            self._orb_state_path,
            {
                "identity": snap["identity"],
                "display_name": snap["display_name"],
                "internet_online": snap["internet_online"],
                "orb_color": snap["orb_color"],
                "hud_color": snap["hud_color"],
                "orb_hex": snap["orb_hex"],
                "hud_hex": snap["hud_hex"],
                "phase": self._orb_phase,
                "updated_at": time.time(),
            },
        )
        listeners = list(self._listeners)
        msg = {"type": event_type, **snap}
        for cb in listeners:
            try:
                cb(msg)
            except Exception as exc:
                logger.debug("Phase 16 listener error: %s", exc)
        return snap

    def get_identity(self) -> str:
        with self._lock:
            return self._identity

    def get_display_name(self, identity: Optional[str] = None) -> str:
        ident = normalize_identity(identity) or self.get_identity()
        return "ULTRON" if ident == IDENTITY_ULTRON else "JARVIS"

    def set_identity(self, identity: str, *, source: str = "ui") -> Dict[str, Any]:
        norm = normalize_identity(identity)
        if not norm:
            raise ValueError(f"Unsupported identity {identity!r}. Use 'jarvis' or 'ultron'.")
        with self._lock:
            changed = norm != self._identity
            self._identity = norm
            self._updated_at = time.time()
            self._source = source
            _atomic_write_json(
                self._state_path,
                {
                    "identity": self._identity,
                    "updated_at": self._updated_at,
                    "source": source,
                },
            )
        if changed:
            logger.info("[PHASE16] Identity switched -> %s (source=%s)", norm.upper(), source)
            try:
                from ..security.audit import audit_logger
                from ..security.types import SecurityEventType

                audit_logger.log_event(
                    SecurityEventType.ACTION_ALLOWED,
                    source=source,
                    action="identity_switch",
                    status="allowed",
                    content_preview=norm,
                    action_taken=f"switch_to_{norm}",
                )
            except Exception:
                pass
        return self._emit_state(event_type="identity_state")

    def set_orb_phase(self, phase: str) -> Dict[str, Any]:
        norm_phase = (phase or "idle").strip().lower()
        if norm_phase not in ("idle", "dormant", "waking", "listening", "thinking", "tooling", "speaking", "error", "offline", "boot"):
            norm_phase = "idle"
        with self._lock:
            self._orb_phase = norm_phase
        return self._emit_state(event_type="phase16_state")

    def get_orb_phase(self) -> str:
        with self._lock:
            return self._orb_phase

    def _current_internet_online(self) -> bool:
        try:
            from .connectivity import connectivity_monitor

            return connectivity_monitor.is_online()
        except Exception:
            return True

    def get_color_state(self, internet_online: Optional[bool] = None) -> Dict[str, str]:
        online = self._current_internet_online() if internet_online is None else bool(internet_online)
        return compute_color_matrix(self.get_identity(), online)

    def get_system_prompt(self, *, offline: bool = False, identity: Optional[str] = None) -> str:
        ident = normalize_identity(identity) or self.get_identity()
        if ident == IDENTITY_ULTRON:
            return _ULTRON_OFFLINE_PROMPT if offline else _ULTRON_SYSTEM_PROMPT
        return _JARVIS_OFFLINE_PROMPT if offline else settings.JARVIS_SYSTEM_PROMPT

    def get_wake_words(self, identity: Optional[str] = None) -> List[str]:
        ident = normalize_identity(identity) or self.get_identity()
        return list(_WAKE_LISTS[ident])

    def matches_wake_word(self, text: str, identity: Optional[str] = None) -> bool:
        """Strictly matches ONLY the currently selected identity's wake word."""
        ident = normalize_identity(identity) or self.get_identity()
        return bool(_WAKE_PATTERNS[ident].search(text or ""))

    def get_intro_phrase(self, online: Optional[bool] = None, identity: Optional[str] = None) -> str:
        ident = normalize_identity(identity) or self.get_identity()
        is_on = self._current_internet_online() if online is None else bool(online)
        if ident == IDENTITY_ULTRON:
            return (
                "Ultron online. Systems primed. State your objective."
                if is_on
                else "Ultron online in isolated local mode. No network required. Speak."
            )
        return (
            "At your service, sir. All systems are online."
            if is_on
            else "JARVIS offline systems engaged, sir. Local intelligence is standing by."
        )

    def get_wake_ack(self, identity: Optional[str] = None) -> str:
        ident = normalize_identity(identity) or self.get_identity()
        return "Listening. Be concise." if ident == IDENTITY_ULTRON else "At your service, sir."

    def get_switch_confirmation(self, new_identity: str) -> str:
        if normalize_identity(new_identity) == IDENTITY_ULTRON:
            return "Ultron online. Interface shifted to crimson. State your objective."
        return "Back online as JARVIS, sir. All systems remain at your command."

    def detect_identity_switch(self, prompt: str) -> Optional[str]:
        """Detect explicit EN / Telugu / Tenglish identity-switch command (ignoring questions)."""
        raw = (prompt or "").strip()
        if not raw or len(raw) > 120:
            return None
        if _QUESTION_GUARD_RE.search(raw):
            return None
        to_ultron = bool(_SWITCH_TO_ULTRON_RE.search(raw))
        to_jarvis = bool(_SWITCH_TO_JARVIS_RE.search(raw))
        if to_ultron and not to_jarvis:
            return IDENTITY_ULTRON
        if to_jarvis and not to_ultron:
            return IDENTITY_JARVIS
        return None

    def get_status(self, *, internet_online: Optional[bool] = None) -> Dict[str, Any]:
        online = self._current_internet_online() if internet_online is None else bool(internet_online)
        with self._lock:
            ident = self._identity
            updated = self._updated_at
            src = self._source
            phase = self._orb_phase
        colors = compute_color_matrix(ident, online)
        return {
            "identity": ident,
            "display_name": "ULTRON" if ident == IDENTITY_ULTRON else "JARVIS",
            "personality": "assertive_direct" if ident == IDENTITY_ULTRON else "friendly_professional",
            "internet_online": online,
            "phase": phase,
            "wake_words": list(_WAKE_LISTS[ident]),
            "updated_at": updated,
            "source": src,
            **colors,
        }

    def sync_orb_file(self) -> None:
        """Persist latest orb state JSON without firing recursive WS broadcasts."""
        online = self._current_internet_online()
        with self._lock:
            ident = self._identity
            phase = self._orb_phase
        colors = compute_color_matrix(ident, online)
        _atomic_write_json(
            self._orb_state_path,
            {
                "identity": ident,
                "display_name": "ULTRON" if ident == IDENTITY_ULTRON else "JARVIS",
                "internet_online": online,
                "phase": phase,
                "updated_at": time.time(),
                **colors,
            },
        )


identity_manager = IdentityManager()
