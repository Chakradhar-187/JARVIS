"""Background Reminder Scheduler for JARVIS Phase 4/8.

Polls `assistant_service.get_due_reminders()` periodically during backend runtime
and pushes real-time WebSocket notifications when reminders mature, while
respecting SecurityGateway Emergency Stop state.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Iterator, Optional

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
        self._check_lock = threading.Lock()
        self._pause_depth = 0
        self._pause_lock = threading.Lock()

    @contextlib.contextmanager
    def pause_polling(self) -> Iterator[None]:
        """Temporarily pause background polling (e.g., deterministic checks / tests)."""
        with self._pause_lock:
            self._pause_depth += 1
        try:
            yield
        finally:
            with self._pause_lock:
                self._pause_depth = max(0, self._pause_depth - 1)

    @property
    def is_polling_paused(self) -> bool:
        with self._pause_lock:
            return self._pause_depth > 0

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

    def _claim_due_atomic(self):
        with self._check_lock:
            return assistant_service.get_due_reminders()

    async def check_once(self, *, force: bool = False) -> int:
        """Check due reminders once and broadcast to connected clients. Returns count delivered."""
        if security_gateway.is_emergency_stopped():
            return 0
        if not force and self.is_polling_paused:
            return 0
        try:
            due = await asyncio.to_thread(self._claim_due_atomic)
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

        payload = {
            "type": "reminder_due",
            "reminders": due,
            "speech_response": speech,
        }
        try:
            if manager.active_connections:
                running_loop = asyncio.get_running_loop()
                if manager._loop is not None and manager._loop.is_running() and manager._loop is not running_loop:
                    asyncio.run_coroutine_threadsafe(manager.broadcast_json(payload), manager._loop)
                else:
                    await manager.broadcast_json(payload)
        except Exception as exc:
            logger.debug("Reminder broadcast failed: %s", exc)
        return len(due)

    async def _run_loop(self) -> None:
        stop_ev = self._stop_event
        # Brief initial grace so startup handshakes / immediate test fixtures do not race t=0 poll.
        try:
            if stop_ev is not None:
                await asyncio.wait_for(stop_ev.wait(), timeout=min(2.0, self._interval))
                return
        except asyncio.TimeoutError:
            pass
        while stop_ev is not None and not stop_ev.is_set():
            if not self.is_polling_paused:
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
