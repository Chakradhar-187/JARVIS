"""Background Reminder Scheduler for JARVIS Phase 4/8.

Polls `assistant_service.get_due_reminders()` periodically during backend runtime
and pushes real-time WebSocket notifications when reminders mature, while
respecting SecurityGateway Emergency Stop state.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from ...security.gateway import security_gateway
from ...websocket.manager import manager
from .assistant_service import assistant_service

logger = logging.getLogger("jarvis.assistant.scheduler")


class ReminderScheduler:
    """Async background loop checking due SQLite reminders safely."""

    def __init__(self, poll_interval_sec: float = 15.0) -> None:
        self._interval = max(5.0, float(poll_interval_sec))
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            from ...phase9.scheduler import persistent_scheduler
            persistent_scheduler.recover_on_startup()
        except Exception as exc:
            logger.debug("Phase 9 startup recovery skipped: %s", exc)
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="jarvis-reminder-scheduler")
        logger.info("ReminderScheduler started (unified Phase 4/9 poll=%.1fs).", self._interval)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            from ...phase9.scheduler import persistent_scheduler
            await persistent_scheduler.stop()
        except Exception:
            pass
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("ReminderScheduler stop exception: %s", exc)
        logger.info("ReminderScheduler stopped.")

    async def check_once(self) -> int:
        """Check due reminders once and broadcast to connected clients. Returns count delivered."""
        if security_gateway.is_emergency_stopped():
            return 0
        try:
            due = await asyncio.to_thread(assistant_service.get_due_reminders)
        except Exception as exc:
            logger.error("Reminder check failed: %s", exc)
            return 0

        if not due:
            return 0

        titles = [str(r.get("title") or "Untitled reminder") for r in due]
        if len(titles) == 1:
            speech = f"Reminder due now, sir: {titles[0]}."
        else:
            speech = f"You have {len(titles)} reminders due now, sir: {', '.join(titles[:3])}."

        try:
            await manager.broadcast_json(
                {
                    "type": "reminder_due",
                    "reminders": due,
                    "speech_response": speech,
                }
            )
        except Exception as exc:
            logger.debug("Reminder broadcast failed: %s", exc)
        return len(due)

    async def _run_loop(self) -> None:
        stop_ev = self._stop_event
        while stop_ev is not None and not stop_ev.is_set():
            await self.check_once()
            try:
                from ...phase9.scheduler import persistent_scheduler
                await asyncio.to_thread(persistent_scheduler.tick_once, synchronous=False)
            except Exception as exc:
                logger.debug("Phase 9 unified tick error: %s", exc)
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                continue


reminder_scheduler = ReminderScheduler()
