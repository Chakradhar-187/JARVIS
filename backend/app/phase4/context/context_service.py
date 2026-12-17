"""
JARVIS Desktop Context Service v4.0
Tracks active window and maintains conversational task context.
"""

import logging
import time
from typing import Optional, Dict, Any, List

logger = logging.getLogger("jarvis.context")


class ContextService:
    def __init__(self):
        self._last_active: Dict[str, Any] = {}
        self._task_context: List[Dict[str, Any]] = []
        self._last_updated: float = 0

    def update_context(self, window_info: Dict[str, Any]):
        self._last_active = window_info
        self._last_updated = time.time()
        frame = {**window_info, "timestamp": self._last_updated}
        self._task_context.append(frame)
        if len(self._task_context) > 5:
            self._task_context.pop(0)

    def _refresh_live_hwnd(self) -> Dict[str, Any]:
        """Always query live foreground HWND to prevent stale cached telemetry."""
        try:
            from ..screen.screen_service import screen_service
            live = screen_service._get_active_window_info()
            if live and live.get("hwnd"):
                self.update_context(live)
                return live
        except Exception:
            pass
        return self._last_active

    def get_current_context(self) -> Dict[str, Any]:
        cur = self._refresh_live_hwnd()
        return {
            "active_window": cur,
            "last_updated": self._last_updated,
            "context_age_sec": round(time.time() - self._last_updated, 1) if self._last_updated else None
        }

    def enrich_prompt(self, user_text: str) -> str:
        win = self._refresh_live_hwnd()
        if not win or not win.get("title"):
            return user_text
        ctx = f"[Active window: {win.get('title', '?')} (hwnd={win.get('hwnd', 0)}) | {win.get('process', '?')}]"
        return f"{user_text}\n\n{ctx}"


context_service = ContextService()
