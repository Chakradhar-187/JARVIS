"""
Phase 13 Real-Time Interruption Engine (Natural-Language EN/Telugu/Tenglish + Double-Escape Hook).

Adapted in pure Python from Freefall's `is_stop()` and double-Escape cancellation pattern
(Copyright (c) 2026 Freefall contributors, MIT License).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("jarvis.phase13.interrupt")

# Target-specific media/app/task commands that must NOT be hijacked as self-speech interruption
_MEDIA_OR_TARGET_EXCLUSIONS = re.compile(
    r"\b(?:youtube|song|music|video|track|audio|spotify|vlc|netflix|movie|chrome|browser|whatsapp|"
    r"notepad|app|application|server|reminder|alarm|timer|task|job|file|tab|window|email|download|"
    r"camera|screen|script|process|playlist|paata|pata|video\s+ni|song\s+ni|music\s+ni)\b",
    re.IGNORECASE,
)

# Pure self-interruption / barge-in patterns (English, Telugu script, Tenglish)
_EXACT_EN_INTERRUPT = re.compile(
    r"^(?:hey\s+|ok\s+|okay\s+)?(?:jarvis[,\s]+)?(?:"
    r"stop|stop\s+it|stop\s+talking|stop\s+speaking|stop\s+now|please\s+stop|enough|that'?s\s+enough|"
    r"hold\s+on|wait|wait\s+a\s+(?:sec|second|moment|minute)|one\s+second|hang\s+on|pause|"
    r"cancel|cancel\s+it|cancel\s+that|never\s*mind|forget\s+it|abort|be\s+quiet|quiet|silence|shut\s+up|"
    r"mute\s+yourself|skip\s+it|don'?t\s+continue|stop\s+what\s+you'?re\s+doing"
    r")[\s.!?,]*$",
    re.IGNORECASE,
)

_EXACT_TE_SCRIPT_INTERRUPT = re.compile(
    r"^(?:హే\s+|ఓకే\s+)?(?:జార్విస్[,\s]+)?(?:"
    r"ఆగు|ఆపు|ఆపేయి|ఆపేయ్|ఆపండి|ఆగండి|వద్దు|చాలు|ఉండు|ఉండండి|నిల్పు|నిలిపివేయి|"
    r"రద్దు\s*చేయి|రద్దు\s*చెయ్యి|మాట్లాడకు|ఆపేసేయ్|సరే\s*వద్దు|అక్కర్లేదు|సైలెంట్|ఇంక\s*చాలు|కాసేపు\s*ఆగు"
    r")[\s.!?,।]*$",
)

_EXACT_TENGLISH_INTERRUPT = re.compile(
    r"^(?:hey\s+|ok\s+|okay\s+|arey\s+)?(?:jarvis[,\s]+)?(?:"
    r"aagu|aapu|apeyi|aapeyi|aapey|aapandi|aagandi|vaddu|oddu|chalu|inka\s+chalu|undandi|kasepu\s+aagu|"
    r"nilpu|stop\s+cheyi|stop\s+cheyyi|cancel\s+cheyi|cancel\s+cheyyi|aapesei|aapesey|"
    r"matladaku|maatalu\s+aapu|silent\s+ga\s+undu|oddu\s+le|vaddu\s+le|akkarledu|hold\s+cheyi"
    r")[\s.!?,]*$",
    re.IGNORECASE,
)

_LEADING_INTERRUPT = re.compile(
    r"^(?:wait|hold\s+on|stop|aagu|aapu|aapeyi|vaddu|oddu|ఆగు|ఆపు|ఆపేయి|వద్దు)[,\s]+(?:that|it|talking|speaking|now|cheppadam|matladadam)?\s*(?:please|sir|jarvis|ra|le)?[\s.!?,]*$",
    re.IGNORECASE,
)


def detect_interruption_intent(text: str, *, is_busy: bool = False) -> Dict[str, Any]:
    """
    Classify whether `text` is a natural-language request to interrupt JARVIS's current speech
    or active turn (in English, Telugu, or Tenglish) rather than a media/app control command.
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 85:
        return {"is_interruption": False, "kind": "none", "language": "en", "confidence": 0.0, "reason": ""}

    # Guard: never hijack media/app/task commands like "stop youtube", "pause the song", "cancel my reminder"
    if _MEDIA_OR_TARGET_EXCLUSIONS.search(raw):
        return {
            "is_interruption": False,
            "kind": "none",
            "language": "en",
            "confidence": 0.0,
            "reason": "target_specific_command",
        }

    if _EXACT_TE_SCRIPT_INTERRUPT.match(raw):
        return {
            "is_interruption": True,
            "kind": "task_cancel" if re.search(r"రద్దు|నిలిపివేయి", raw) else "speech_stop",
            "language": "te",
            "confidence": 0.96,
            "reason": "telugu_interrupt_phrase",
        }

    if _EXACT_TENGLISH_INTERRUPT.match(raw):
        return {
            "is_interruption": True,
            "kind": "task_cancel" if re.search(r"cancel|stop\s+chey|nilpu", raw, re.IGNORECASE) else "speech_stop",
            "language": "en-te",
            "confidence": 0.94,
            "reason": "tenglish_interrupt_phrase",
        }

    if _EXACT_EN_INTERRUPT.match(raw):
        kind = "task_cancel" if re.search(r"\b(cancel|abort|stop\s+what)\b", raw, re.IGNORECASE) else "speech_stop"
        return {
            "is_interruption": True,
            "kind": kind,
            "language": "en",
            "confidence": 0.95,
            "reason": "english_interrupt_phrase",
        }

    if is_busy and _LEADING_INTERRUPT.match(raw):
        lang = "te" if re.search(r"[\u0C00-\u0C7F]", raw) else ("en-te" if re.search(r"aagu|aapu|aapeyi|vaddu|oddu", raw, re.IGNORECASE) else "en")
        return {
            "is_interruption": True,
            "kind": "speech_stop",
            "language": lang,
            "confidence": 0.85,
            "reason": "busy_leading_interrupt",
        }

    return {"is_interruption": False, "kind": "none", "language": "en", "confidence": 0.0, "reason": ""}


class GlobalEscapeHook:
    """
    Optional non-blocking global double-Escape keyboard cancellation hook (Freefall Esc-x2 pattern).
    Never swallows keystrokes, runs passively in a daemon thread, and degrades cleanly if unavailable.
    """

    def __init__(self, double_tap_window_sec: float = 0.45) -> None:
        self._window = double_tap_window_sec
        self._last_esc_ts: float = 0.0
        self._listener: Any = None
        self._lock = threading.Lock()
        self._enabled = False
        self._triggers = 0
        self._callback: Optional[Callable[[str], None]] = None
        self._last_error = ""

    def start(self, callback: Callable[[str], None]) -> Dict[str, Any]:
        with self._lock:
            self._callback = callback
            if self._listener is not None and self._enabled:
                return self.get_status()
            try:
                from pynput import keyboard

                def _on_press(key: Any) -> None:
                    try:
                        if key != keyboard.Key.esc:
                            return
                        now = time.monotonic()
                        if (now - self._last_esc_ts) <= self._window:
                            self._last_esc_ts = 0.0
                            self._triggers += 1
                            cb = self._callback
                            if cb:
                                try:
                                    cb("global_double_escape")
                                except Exception as cb_exc:
                                    logger.debug("Global Escape callback error: %s", cb_exc)
                        else:
                            self._last_esc_ts = now
                    except Exception:
                        pass

                listener = keyboard.Listener(on_press=_on_press, daemon=True)
                listener.start()
                self._listener = listener
                self._enabled = True
                self._last_error = ""
                logger.info("Global double-Escape interruption hook enabled (window=%.0fms).", self._window * 1000)
            except Exception as exc:
                self._enabled = False
                self._listener = None
                self._last_error = str(exc)
                logger.debug("Global double-Escape hook unavailable: %s", exc)
            return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            listener = self._listener
            self._listener = None
            self._enabled = False
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
            return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        return {
            "enabled": self._enabled,
            "double_tap_window_ms": int(self._window * 1000),
            "triggers": self._triggers,
            "last_error": self._last_error,
        }


global_escape_hook = GlobalEscapeHook()
