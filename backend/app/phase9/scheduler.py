"""
JARVIS Phase 9 — Persistent AgentScheduler, Checkpointing & Unified Execution Engine.

Adapted modularly from OpenJarvis `agents/scheduler.py` & operative persistence
patterns (`Apache License 2.0`), unified cleanly with Phase 4 `ReminderScheduler`
and governed by Phase 5 `SecurityGateway`, `ApprovalStore`, `AuditLogger`, and
Emergency Stop.

Key properties:
  - SQLite-backed persistence (`data/jarvis_phase9.db`, WAL mode) across restarts
  - Supports one-time, interval, daily HH:MM, 5-field cron, and natural language
  - Atomic claim & UNIQUE(job_id, scheduled_slot) duplicate execution prevention
  - Missed-task handling (`run_once` or `skip` without burst storms)
  - Step-level task checkpointing, pause, resume, cancel, retry & token/concurrency limits
  - Immediate halt when SecurityGateway Emergency Stop is active
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.redaction import strip_credentials
from ..security.types import SecurityEventType

logger = logging.getLogger("jarvis.phase9.scheduler")

_BASE_DIR = Path(__file__).resolve().parents[2]
PHASE9_DB_PATH = str((_BASE_DIR / "data" / "jarvis_phase9.db").resolve())


# ---------------------------------------------------------------------------
# Cron & Natural-Language Schedule Parsing (pure Python, zero extra binaries)
# ---------------------------------------------------------------------------

def _parse_cron_field(field: str, min_val: int, max_val: int) -> set[int]:
    """Parse one standard cron field (`*`, `*/n`, `a`, `a-b`, `a,b`)."""
    vals: set[int] = set()
    for part in str(field or "").split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron part in {field!r}")
        step = 1
        if "/" in part:
            base, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"Invalid cron step {step_s!r}")
        else:
            base = part

        if base == "*":
            lo, hi = min_val, max_val
        elif "-" in base:
            lo_s, hi_s = base.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
        else:
            num = int(base)
            lo = num
            hi = max_val if "/" in part else num

        if lo < min_val or hi > max_val or lo > hi:
            raise ValueError(f"Cron value out of range [{min_val},{max_val}]: {part!r}")
        vals.update(range(lo, hi + 1, step))
    return vals


def validate_cron_expr(expr: str) -> Tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Validate and parse a 5-field cron expression: `min hour dom month dow`."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(f"Cron expression must have 5 fields, got {len(parts)}: {expr!r}")
    mins = _parse_cron_field(parts[0], 0, 59)
    hours = _parse_cron_field(parts[1], 0, 23)
    doms = _parse_cron_field(parts[2], 1, 31)
    months = _parse_cron_field(parts[3], 1, 12)
    # Support Sunday as 0 or 7; Python weekday(): Mon=0..Sun=6 -> convert to cron Sun=0, Mon=1..Sat=6
    raw_dows = _parse_cron_field(parts[4], 0, 7)
    dows = {0 if d == 7 else d for d in raw_dows}
    return mins, hours, doms, months, dows


def next_cron_run(expr: str, after_ts: Optional[float] = None) -> float:
    """Compute the next local timestamp strictly after *after_ts* matching 5-field cron."""
    mins, hours, doms, months, dows = validate_cron_expr(expr)
    base_dt = datetime.fromtimestamp(after_ts if after_ts is not None else time.time())
    cand = base_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Bounded search up to 370 days ahead (handles leap years cleanly without long loops)
    limit = cand + timedelta(days=370)
    while cand <= limit:
        if cand.month not in months:
            # Fast jump to first day of next month
            if cand.month == 12:
                cand = cand.replace(year=cand.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cand = cand.replace(month=cand.month + 1, day=1, hour=0, minute=0)
            continue
        cron_dow = (cand.weekday() + 1) % 7
        if cand.day not in doms or cron_dow not in dows:
            cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cand.hour not in hours:
            cand = cand + timedelta(hours=1)
            cand = cand.replace(minute=0)
            continue
        if cand.minute in mins:
            return cand.timestamp()
        cand += timedelta(minutes=1)
    raise ValueError(f"No matching run found within 370 days for cron {expr!r}")


def _parse_hhmm(raw_time: str) -> Tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$", raw_time.strip(), re.IGNORECASE)
    if not m:
        raise ValueError(f"Invalid time format: {raw_time!r}")
    hh = int(m.group(1))
    mm = int(m.group(2) or 0)
    ampm = (m.group(3) or "").lower()
    if ampm == "pm" and hh < 12:
        hh += 12
    elif ampm == "am" and hh == 12:
        hh = 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Time out of range: {raw_time!r}")
    return hh, mm


def parse_natural_schedule(
    text: str,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Parse natural language / cron / ISO schedules into normalized job schedule spec."""
    raw = (text or "").strip()
    now_ts = float(now if now is not None else time.time())
    if not raw:
        return {"schedule_kind": "once", "schedule_expr": str(round(now_ts, 3)), "next_run_at": now_ts, "max_runs": 1, "human": "immediately"}

    low = raw.lower()

    # 1. Explicit 5-field cron expression
    cron_m = re.search(r"(?:cron\s*[:=]?\s*)?([*/0-9,-]+\s+[*/0-9,-]+\s+[*/0-9,-]+\s+[*/0-9,-]+\s+[*/0-9,-]+)", raw)
    if cron_m:
        expr = " ".join(cron_m.group(1).split())
        validate_cron_expr(expr)
        nxt = next_cron_run(expr, after_ts=now_ts - 0.001)
        return {"schedule_kind": "cron", "schedule_expr": expr, "next_run_at": nxt, "max_runs": 0, "human": f"cron ({expr})"}

    # 2. Relative one-time delay: "in 10 seconds", "in 5 minutes", "after 2 hours"
    m_in = re.search(r"\b(?:in|after)\s+(\d+(?:\.\d+)?)\s*(sec(?:ond)?s?|s|min(?:ute)?s?|m|hours?|hrs?|h|days?|d)\b", low)
    if m_in and not re.search(r"\bevery\b", low):
        qty = float(m_in.group(1))
        unit = m_in.group(2)[0]
        mult = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]
        target = now_ts + max(0.05, qty * mult)
        return {"schedule_kind": "once", "schedule_expr": str(round(target, 3)), "next_run_at": target, "max_runs": 1, "human": f"in {m_in.group(1)} {m_in.group(2)}"}

    # 3. Recurring interval: "every 30 seconds", "every 15 minutes", "every 2 hours", "hourly"
    m_every = re.search(r"\bevery\s+(\d+(?:\.\d+)?)?\s*(sec(?:ond)?s?|min(?:ute)?s?|hours?|hrs?|days?)\b", low)
    if m_every and not re.search(r"\bevery\s+(?:day|morning|evening|night|weekday)\b.*\bat\b", low):
        qty = float(m_every.group(1) or 1.0)
        unit = m_every.group(2)[0]
        mult = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]
        sec = max(1.0, qty * mult)
        nxt = now_ts + sec
        return {"schedule_kind": "interval", "schedule_expr": str(sec), "next_run_at": nxt, "max_runs": 0, "human": f"every {int(sec) if sec.is_integer() else sec}s"}
    if "hourly" in low or "every hour" in low:
        return {"schedule_kind": "interval", "schedule_expr": "3600", "next_run_at": now_ts + 3600.0, "max_runs": 0, "human": "every hour"}

    # 4. Recurring weekday/daily at time: "every morning at 8am", "every day at 09:30", "every weekday at 9am"
    if any(k in low for k in ("every day", "daily", "every morning", "every evening", "every night", "every weekday", "weekdays")):
        is_weekday = "weekday" in low
        m_at = re.search(r"\bat\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", low)
        if m_at:
            hh, mm = _parse_hhmm(m_at.group(1))
        elif "morning" in low:
            hh, mm = 8, 0
        elif "evening" in low:
            hh, mm = 18, 0
        elif "night" in low:
            hh, mm = 21, 0
        else:
            hh, mm = 9, 0
        if is_weekday:
            expr = f"{mm} {hh} * * 1-5"
            nxt = next_cron_run(expr, after_ts=now_ts - 0.001)
            return {"schedule_kind": "cron", "schedule_expr": expr, "next_run_at": nxt, "max_runs": 0, "human": f"weekdays at {hh:02d}:{mm:02d}"}
        dt = datetime.fromtimestamp(now_ts).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if dt.timestamp() <= now_ts:
            dt += timedelta(days=1)
        return {"schedule_kind": "daily", "schedule_expr": f"{hh:02d}:{mm:02d}", "next_run_at": dt.timestamp(), "max_runs": 0, "human": f"daily at {hh:02d}:{mm:02d}"}

    # 5. One-time absolute clock time: "tomorrow at 9am", "today at 5pm", "at 14:30"
    m_clock = re.search(r"(?:(today|tomorrow)\s+)?\bat\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", low)
    if m_clock:
        day_word = (m_clock.group(1) or "").lower()
        hh, mm = _parse_hhmm(m_clock.group(2))
        dt = datetime.fromtimestamp(now_ts).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if day_word == "tomorrow":
            if dt.timestamp() <= now_ts:
                dt += timedelta(days=1)
            elif dt.date() == datetime.fromtimestamp(now_ts).date():
                dt += timedelta(days=1)
        elif dt.timestamp() <= now_ts:
            dt += timedelta(days=1)
        return {"schedule_kind": "once", "schedule_expr": str(round(dt.timestamp(), 3)), "next_run_at": dt.timestamp(), "max_runs": 1, "human": dt.strftime("%Y-%m-%d %H:%M")}

    # 6. ISO timestamp literal
    try:
        iso_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        ts = iso_dt.timestamp()
        return {"schedule_kind": "once", "schedule_expr": str(round(ts, 3)), "next_run_at": ts, "max_runs": 1, "human": raw}
    except Exception:
        pass

    # Fallback: run immediately as one-shot if unrecognized timestamp
    return {"schedule_kind": "once", "schedule_expr": str(round(now_ts, 3)), "next_run_at": now_ts, "max_runs": 1, "human": "now"}


def compute_next_slot(
    schedule_kind: str,
    schedule_expr: str,
    current_slot_ts: float,
    now_ts: float,
    *,
    missed_policy: str = "run_once",
) -> Tuple[Optional[float], int]:
    """Compute the next scheduled timestamp strictly in the future and how many slots elapsed."""
    kind = (schedule_kind or "once").lower()
    if kind == "once":
        return None, 1

    if kind == "interval":
        interval = max(1.0, float(schedule_expr or 60.0))
        if current_slot_ts > now_ts:
            return current_slot_ts + interval, 0
        # Advance cleanly without catch-up burst
        elapsed = max(0.0, now_ts - current_slot_ts)
        steps = int(elapsed // interval) + 1
        return current_slot_ts + (steps * interval), steps

    if kind == "daily":
        hh, mm = _parse_hhmm(schedule_expr or "09:00")
        base_dt = datetime.fromtimestamp(max(current_slot_ts, now_ts))
        nxt = base_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        while nxt.timestamp() <= max(current_slot_ts, now_ts):
            nxt += timedelta(days=1)
        return nxt.timestamp(), 1

    if kind == "cron":
        nxt = next_cron_run(schedule_expr, after_ts=max(current_slot_ts, now_ts))
        return nxt, 1

    return None, 1


# ---------------------------------------------------------------------------
# Persistent AgentScheduler & Checkpoint Store
# ---------------------------------------------------------------------------

JobHandler = Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]
CheckpointStepFn = Callable[[int, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]


class PersistentAgentScheduler:
    """SQLite-persisted AgentScheduler with checkpointing and Emergency Stop governance."""

    def __init__(
        self,
        db_path: str = PHASE9_DB_PATH,
        *,
        poll_interval_sec: float = 2.0,
        max_concurrent_jobs: int = 2,
    ) -> None:
        self.db_path = db_path
        self._interval = max(0.25, float(poll_interval_sec))
        self._max_concurrent = max(1, int(max_concurrent_jobs))
        self._lock = threading.RLock()
        self._init_done = False
        self._handlers: Dict[str, JobHandler] = {}
        self._checkpoint_runners: Dict[str, CheckpointStepFn] = {}
        self._active_runs: Dict[str, threading.Event] = {}  # job_id/task_id -> cancel_event
        self._active_workers: set[threading.Thread] = set()
        self._concurrency_sem = threading.BoundedSemaphore(self._max_concurrent)
        self._loop_task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._event_broadcaster: Optional[Callable[[Dict[str, Any]], None]] = None
        security_gateway.register_cancel_hook("phase9_scheduler", self.emergency_halt)

    def set_event_broadcaster(self, fn: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._event_broadcaster = fn

    def _emit_hud(self, payload: Dict[str, Any]) -> None:
        cb = self._event_broadcaster
        if cb:
            try:
                cb(payload)
            except Exception:
                pass

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if self._init_done:
            return
        with self._lock:
            if self._init_done:
                return
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_jobs (
                    id                TEXT PRIMARY KEY,
                    name              TEXT NOT NULL,
                    job_type          TEXT NOT NULL,
                    payload_json      TEXT NOT NULL DEFAULT '{}',
                    schedule_kind     TEXT NOT NULL,
                    schedule_expr     TEXT NOT NULL DEFAULT '',
                    status            TEXT NOT NULL DEFAULT 'active',
                    next_run_at       REAL,
                    last_run_at       REAL,
                    last_status       TEXT NOT NULL DEFAULT 'pending',
                    last_result_json  TEXT NOT NULL DEFAULT '{}',
                    last_error        TEXT NOT NULL DEFAULT '',
                    run_count         INTEGER NOT NULL DEFAULT 0,
                    max_runs          INTEGER NOT NULL DEFAULT 0,
                    max_concurrency   INTEGER NOT NULL DEFAULT 1,
                    token_budget      INTEGER NOT NULL DEFAULT 40000,
                    timeout_sec       INTEGER NOT NULL DEFAULT 120,
                    max_retries       INTEGER NOT NULL DEFAULT 1,
                    missed_policy     TEXT NOT NULL DEFAULT 'run_once',
                    created_by        TEXT NOT NULL DEFAULT 'user',
                    created_at        REAL NOT NULL,
                    updated_at        REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS job_executions (
                    run_id            TEXT PRIMARY KEY,
                    job_id            TEXT NOT NULL REFERENCES scheduled_jobs(id) ON DELETE CASCADE,
                    scheduled_slot    REAL NOT NULL,
                    status            TEXT NOT NULL DEFAULT 'running',
                    attempt           INTEGER NOT NULL DEFAULT 1,
                    started_at        REAL NOT NULL,
                    finished_at       REAL,
                    tokens_used       INTEGER NOT NULL DEFAULT 0,
                    result_preview    TEXT NOT NULL DEFAULT '',
                    error             TEXT NOT NULL DEFAULT '',
                    UNIQUE(job_id, scheduled_slot)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sched_due ON scheduled_jobs(status, next_run_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_exec_job ON job_executions(job_id, started_at)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_checkpoints (
                    task_id            TEXT PRIMARY KEY,
                    task_type          TEXT NOT NULL,
                    title              TEXT NOT NULL,
                    status             TEXT NOT NULL DEFAULT 'running',
                    current_step_index INTEGER NOT NULL DEFAULT 0,
                    total_steps        INTEGER NOT NULL DEFAULT 0,
                    steps_json         TEXT NOT NULL DEFAULT '[]',
                    state_json         TEXT NOT NULL DEFAULT '{}',
                    tokens_used        INTEGER NOT NULL DEFAULT 0,
                    token_budget       INTEGER NOT NULL DEFAULT 50000,
                    last_error         TEXT NOT NULL DEFAULT '',
                    created_at         REAL NOT NULL,
                    updated_at         REAL NOT NULL
                )
                """
            )
            conn.commit()
            self._init_done = True

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        with self._lock:
            self._handlers[job_type] = handler

    def register_checkpoint_runner(self, task_type: str, runner: CheckpointStepFn) -> None:
        with self._lock:
            self._checkpoint_runners[task_type] = runner

    def recover_on_startup(self) -> Dict[str, int]:
        """Reconcile interrupted runs from prior process exit and normalize missed slots safely."""
        now = time.time()
        interrupted_runs = 0
        interrupted_tasks = 0
        skipped_missed = 0
        with self._lock:
            conn = self._connect()
            try:
                cur_runs = conn.execute("UPDATE job_executions SET status='interrupted', finished_at=? WHERE status='running'", (now,))
                interrupted_runs = int(cur_runs.rowcount or 0)

                cur_cp = conn.execute(
                    "UPDATE task_checkpoints SET status='paused', updated_at=? WHERE status='running'",
                    (now,),
                )
                interrupted_tasks = int(cur_cp.rowcount or 0)

                due_jobs = conn.execute(
                    "SELECT * FROM scheduled_jobs WHERE status='active' AND next_run_at IS NOT NULL AND next_run_at < ?",
                    (now - 5.0,),
                ).fetchall()
                for row in due_jobs:
                    if str(row["missed_policy"] or "run_once") == "skip" and row["schedule_kind"] != "once":
                        nxt, _ = compute_next_slot(str(row["schedule_kind"]), str(row["schedule_expr"]), float(row["next_run_at"]), now)
                        conn.execute(
                            "UPDATE scheduled_jobs SET next_run_at=?, updated_at=? WHERE id=?",
                            (nxt, now, row["id"]),
                        )
                        skipped_missed += 1
                conn.commit()
            finally:
                conn.close()
        if interrupted_runs or interrupted_tasks or skipped_missed:
            logger.info(
                "Phase 9 startup recovery: interrupted_runs=%d paused_checkpoints=%d skipped_missed=%d",
                interrupted_runs,
                interrupted_tasks,
                skipped_missed,
            )
        return {
            "interrupted_runs": interrupted_runs,
            "paused_checkpoints": interrupted_tasks,
            "skipped_missed": skipped_missed,
        }

    # ------------------------------------------------------------------
    # Job Scheduling CRUD & State Controls
    # ------------------------------------------------------------------

    def schedule_job(
        self,
        *,
        name: str,
        job_type: str,
        payload: Optional[Dict[str, Any]] = None,
        schedule_text: Optional[str] = None,
        schedule_kind: Optional[str] = None,
        schedule_expr: Optional[str] = None,
        next_run_at: Optional[float] = None,
        max_runs: Optional[int] = None,
        max_concurrency: int = 1,
        token_budget: int = 40000,
        timeout_sec: int = 120,
        max_retries: int = 1,
        missed_policy: str = "run_once",
        created_by: str = "user",
    ) -> Dict[str, Any]:
        """Persist a new scheduled or recurring background job safely."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}

        now = time.time()
        if schedule_kind:
            kind = schedule_kind.lower().strip()
            expr = str(schedule_expr or "")
            if next_run_at is None:
                if kind == "once":
                    nxt = float(expr or now)
                elif kind == "interval":
                    nxt = now + max(1.0, float(expr or 60.0))
                elif kind == "daily":
                    nxt, _ = compute_next_slot("daily", expr or "09:00", now - 86400, now)
                elif kind == "cron":
                    nxt = next_cron_run(expr, after_ts=now - 0.001)
                else:
                    raise ValueError(f"Unsupported schedule_kind: {kind}")
            else:
                nxt = float(next_run_at)
            eff_max = int(max_runs if max_runs is not None else (1 if kind == "once" else 0))
            human = schedule_text or f"{kind} {expr}".strip()
        else:
            parsed = parse_natural_schedule(schedule_text or "", now=now)
            kind = parsed["schedule_kind"]
            expr = parsed["schedule_expr"]
            nxt = float(next_run_at if next_run_at is not None else parsed["next_run_at"])
            eff_max = int(max_runs if max_runs is not None else parsed["max_runs"])
            human = parsed["human"]

        jid = f"job_{uuid.uuid4().hex[:8]}"
        safe_payload = strip_credentials(json.dumps(payload or {}, default=str))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO scheduled_jobs(
                        id, name, job_type, payload_json, schedule_kind, schedule_expr,
                        status, next_run_at, max_runs, max_concurrency, token_budget,
                        timeout_sec, max_retries, missed_policy, created_by, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        jid,
                        str(name or job_type)[:160],
                        str(job_type)[:60],
                        safe_payload,
                        kind,
                        expr,
                        "active",
                        nxt,
                        max(0, eff_max),
                        max(1, int(max_concurrency or 1)),
                        max(1000, int(token_budget or 40000)),
                        max(5, int(timeout_sec or 120)),
                        max(0, int(max_retries or 0)),
                        "skip" if missed_policy == "skip" else "run_once",
                        str(created_by or "user")[:40],
                        now,
                        now,
                    ),
                )
                conn.commit()
                job = self.get_job(jid)
            finally:
                conn.close()

        audit_logger.log_event(
            SecurityEventType.TOOL_EXECUTED,
            source="phase9_scheduler",
            action="schedule_job",
            status="ok",
            content_preview=f"id={jid} type={job_type} kind={kind} name={name}",
        )
        self._emit_hud({"type": "phase9_update", "event": "job_scheduled", "job": job})
        return {
            "success": True,
            "job": job,
            "speech_response": f"Scheduled '{name}' ({human}), sir.",
        }

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            try:
                d["payload"] = json.loads(d.pop("payload_json", "{}"))
            except Exception:
                d["payload"] = {}
            try:
                d["last_result"] = json.loads(d.pop("last_result_json", "{}"))
            except Exception:
                d["last_result"] = {}
            return d
        finally:
            conn.close()

    def list_jobs(self, *, status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM scheduled_jobs WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, max(1, min(limit, 200))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scheduled_jobs ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END, updated_at DESC LIMIT ?",
                    (max(1, min(limit, 200)),),
                ).fetchall()
            out: List[Dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                try:
                    d["payload"] = json.loads(d.pop("payload_json", "{}"))
                except Exception:
                    d["payload"] = {}
                try:
                    d["last_result"] = json.loads(d.pop("last_result_json", "{}"))
                except Exception:
                    d["last_result"] = {}
                out.append(d)
            return out
        finally:
            conn.close()

    def list_executions(self, *, job_id: Optional[str] = None, limit: int = 40) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM job_executions WHERE job_id = ? ORDER BY started_at DESC LIMIT ?",
                    (job_id, max(1, min(limit, 200))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM job_executions ORDER BY started_at DESC LIMIT ?",
                    (max(1, min(limit, 200)),),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def pause_job(self, job_id: str) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            ev = self._active_runs.get(job_id)
            if ev is not None:
                ev.set()
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE scheduled_jobs SET status='paused', updated_at=? WHERE id=? AND status IN ('active', 'paused')",
                    (now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"Job '{job_id}' not found or already finished."}
            finally:
                conn.close()
        job = self.get_job(job_id)
        self._emit_hud({"type": "phase9_update", "event": "job_paused", "job": job})
        return {"success": True, "job": job, "speech_response": f"Paused scheduled task {job_id}, sir."}

    def resume_job(self, job_id: str) -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    return {"success": False, "error": f"Job '{job_id}' not found."}
                nxt = row["next_run_at"]
                if nxt is None or float(nxt) < now:
                    if row["schedule_kind"] == "once":
                        nxt = now
                    else:
                        nxt, _ = compute_next_slot(str(row["schedule_kind"]), str(row["schedule_expr"]), float(nxt or now), now - 0.001)
                conn.execute(
                    "UPDATE scheduled_jobs SET status='active', next_run_at=?, updated_at=? WHERE id=?",
                    (nxt, now, job_id),
                )
                conn.commit()
            finally:
                conn.close()
        job = self.get_job(job_id)
        self._emit_hud({"type": "phase9_update", "event": "job_resumed", "job": job})
        return {"success": True, "job": job, "speech_response": f"Resumed scheduled task {job_id}, sir."}

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            ev = self._active_runs.get(job_id)
            if ev is not None:
                ev.set()
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE scheduled_jobs SET status='cancelled', updated_at=? WHERE id=?",
                    (now, job_id),
                )
                conn.execute(
                    "UPDATE job_executions SET status='cancelled', finished_at=? WHERE job_id=? AND status='running'",
                    (now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"Job '{job_id}' not found."}
            finally:
                conn.close()
        job = self.get_job(job_id)
        self._emit_hud({"type": "phase9_update", "event": "job_cancelled", "job": job})
        return {"success": True, "job": job, "speech_response": f"Cancelled scheduled task {job_id}, sir."}

    def retry_job(self, job_id: str) -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE scheduled_jobs SET status='active', next_run_at=?, last_error='', updated_at=? WHERE id=?",
                    (now, now, job_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"Job '{job_id}' not found."}
            finally:
                conn.close()
        job = self.get_job(job_id)
        self._emit_hud({"type": "phase9_update", "event": "job_retried", "job": job})
        return {"success": True, "job": job, "speech_response": f"Queued task {job_id} for immediate retry, sir."}

    # ------------------------------------------------------------------
    # Persistent Checkpointed Task API (Pause / Restart / Resume)
    # ------------------------------------------------------------------

    def create_checkpoint_task(
        self,
        *,
        task_type: str,
        title: str,
        steps: List[Dict[str, Any]],
        initial_state: Optional[Dict[str, Any]] = None,
        token_budget: int = 50000,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        tid = task_id or f"cp_{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO task_checkpoints(
                        task_id, task_type, title, status, current_step_index, total_steps,
                        steps_json, state_json, tokens_used, token_budget, last_error, created_at, updated_at
                    ) VALUES (?,?,?,?,0,?,?,?,0,?,'',?,?)
                    """,
                    (
                        tid,
                        task_type,
                        title[:200],
                        "running",
                        len(steps),
                        strip_credentials(json.dumps(steps, default=str)),
                        strip_credentials(json.dumps(initial_state or {}, default=str)),
                        max(1000, int(token_budget)),
                        now,
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        cp = self.get_checkpoint_task(tid)
        self._emit_hud({"type": "phase9_update", "event": "checkpoint_created", "checkpoint": cp})
        return cp  # type: ignore[return-value]

    def update_checkpoint(
        self,
        task_id: str,
        *,
        step_index: int,
        state: Dict[str, Any],
        status: Optional[str] = None,
        tokens_delta: int = 0,
        last_error: str = "",
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT status, tokens_used FROM task_checkpoints WHERE task_id = ?", (task_id,)).fetchone()
                if cur is None:
                    return None
                eff_status = status or cur["status"]
                new_tok = int(cur["tokens_used"] or 0) + max(0, int(tokens_delta or 0))
                conn.execute(
                    """
                    UPDATE task_checkpoints SET
                        current_step_index = ?,
                        state_json = ?,
                        status = ?,
                        tokens_used = ?,
                        last_error = ?,
                        updated_at = ?
                    WHERE task_id = ?
                    """,
                    (
                        int(step_index),
                        strip_credentials(json.dumps(state, default=str)),
                        eff_status,
                        new_tok,
                        strip_credentials(last_error)[:400],
                        now,
                        task_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        cp = self.get_checkpoint_task(task_id)
        self._emit_hud({"type": "phase9_update", "event": "checkpoint_updated", "checkpoint": cp})
        return cp

    def get_checkpoint_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM task_checkpoints WHERE task_id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d["steps"] = json.loads(d.pop("steps_json", "[]") or "[]")
            d["state"] = json.loads(d.pop("state_json", "{}") or "{}")
            return d
        finally:
            conn.close()

    def list_checkpoint_tasks(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM task_checkpoints ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                d["steps"] = json.loads(d.pop("steps_json", "[]") or "[]")
                d["state"] = json.loads(d.pop("state_json", "{}") or "{}")
                out.append(d)
            return out
        finally:
            conn.close()

    def pause_checkpoint_task(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            ev = self._active_runs.get(task_id)
            if ev is not None:
                ev.set()
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE task_checkpoints SET status='paused', updated_at=? WHERE task_id=? AND status IN ('running', 'paused')",
                    (time.time(), task_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"Checkpoint task '{task_id}' not found or already ended."}
            finally:
                conn.close()
        cp = self.get_checkpoint_task(task_id)
        self._emit_hud({"type": "phase9_update", "event": "checkpoint_paused", "checkpoint": cp})
        return {"success": True, "checkpoint": cp, "speech_response": f"Paused persistent task {task_id} at step {cp['current_step_index']}, sir."}

    def cancel_checkpoint_task(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            ev = self._active_runs.get(task_id)
            if ev is not None:
                ev.set()
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE task_checkpoints SET status='cancelled', updated_at=? WHERE task_id=?",
                    (time.time(), task_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return {"success": False, "error": f"Checkpoint task '{task_id}' not found."}
            finally:
                conn.close()
        cp = self.get_checkpoint_task(task_id)
        self._emit_hud({"type": "phase9_update", "event": "checkpoint_cancelled", "checkpoint": cp})
        return {"success": True, "checkpoint": cp, "speech_response": f"Cancelled persistent task {task_id}, sir."}

    def run_checkpoint_task(
        self,
        task_id: str,
        *,
        stop_after_step: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Execute or resume a checkpointed task step-by-step from `current_step_index`."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Emergency Stop is active."}

        cp = self.get_checkpoint_task(task_id)
        if not cp:
            return {"success": False, "error": f"Checkpoint task '{task_id}' not found."}
        if cp["status"] in ("completed", "cancelled"):
            return {"success": cp["status"] == "completed", "checkpoint": cp}

        runner = self._checkpoint_runners.get(cp["task_type"])
        if not runner:
            return {"success": False, "error": f"No checkpoint runner registered for type '{cp['task_type']}'."}

        cancel_ev = threading.Event()
        with self._lock:
            self._active_runs[task_id] = cancel_ev
            conn = self._connect()
            try:
                conn.execute("UPDATE task_checkpoints SET status='running', updated_at=? WHERE task_id=?", (time.time(), task_id))
                conn.commit()
            finally:
                conn.close()

        steps: List[Dict[str, Any]] = cp["steps"]
        state: Dict[str, Any] = dict(cp["state"] or {})
        idx = int(cp["current_step_index"] or 0)
        tokens_used = int(cp["tokens_used"] or 0)
        budget = int(cp["token_budget"] or 50000)

        try:
            while idx < len(steps):
                if cancel_ev.is_set() or security_gateway.is_emergency_stopped():
                    new_st = "cancelled" if security_gateway.is_emergency_stopped() else "paused"
                    self.update_checkpoint(task_id, step_index=idx, state=state, status=new_st)
                    return {"success": False, "status": new_st, "checkpoint": self.get_checkpoint_task(task_id)}

                if tokens_used >= budget:
                    self.update_checkpoint(task_id, step_index=idx, state=state, status="failed", last_error="Token budget exhausted.")
                    return {"success": False, "status": "failed", "error": "Token budget exhausted.", "checkpoint": self.get_checkpoint_task(task_id)}

                step_spec = steps[idx]
                res = runner(idx, step_spec, state)
                if not isinstance(res, dict):
                    res = {"success": False, "error": "Invalid step return"}

                step_tok = int(res.get("tokens_used") or 0)
                tokens_used += step_tok
                if not res.get("success", True):
                    err = str(res.get("error") or "Step failed")
                    self.update_checkpoint(task_id, step_index=idx, state=state, status="failed", tokens_delta=step_tok, last_error=err)
                    return {"success": False, "status": "failed", "error": err, "checkpoint": self.get_checkpoint_task(task_id)}

                if isinstance(res.get("state"), dict):
                    state = res["state"]
                completed_steps = list(state.get("completed_steps", []))
                completed_steps.append(step_spec.get("name") or f"step_{idx}")
                state["completed_steps"] = completed_steps
                idx += 1

                # Re-check cancellation right after completing current step before moving on
                next_status = "completed" if idx >= len(steps) else ("paused" if (stop_after_step is not None and idx >= stop_after_step) else "running")
                if cancel_ev.is_set():
                    next_status = "paused"
                if security_gateway.is_emergency_stopped():
                    next_status = "cancelled"
                self.update_checkpoint(task_id, step_index=idx, state=state, status=next_status, tokens_delta=step_tok)
                if next_status in ("paused", "cancelled"):
                    return {"success": True, "paused": next_status == "paused", "status": next_status, "checkpoint": self.get_checkpoint_task(task_id)}

            return {"success": True, "status": "completed", "checkpoint": self.get_checkpoint_task(task_id)}
        finally:
            with self._lock:
                self._active_runs.pop(task_id, None)

    # ------------------------------------------------------------------
    # Scheduler Execution Loop & Atomic Claim Lock (No Duplicates)
    # ------------------------------------------------------------------

    def _claim_due_jobs(self, now: float) -> List[Tuple[Dict[str, Any], float, str]]:
        """Atomically claim due active jobs with UNIQUE(job_id, scheduled_slot) protection."""
        claimed: List[Tuple[Dict[str, Any], float, str]] = []
        with self._lock:
            if security_gateway.is_emergency_stopped():
                return []
            conn = self._connect()
            try:
                due = conn.execute(
                    """
                    SELECT * FROM scheduled_jobs
                    WHERE status='active' AND next_run_at IS NOT NULL AND next_run_at <= ?
                    ORDER BY next_run_at ASC LIMIT 8
                    """,
                    (now,),
                ).fetchall()
                for row in due:
                    jid = row["id"]
                    slot = float(row["next_run_at"])
                    # Per-job concurrency check
                    running_cnt = conn.execute(
                        "SELECT COUNT(*) FROM job_executions WHERE job_id=? AND status='running'",
                        (jid,),
                    ).fetchone()[0]
                    if int(running_cnt) >= int(row["max_concurrency"] or 1):
                        continue

                    run_id = f"run_{uuid.uuid4().hex[:10]}"
                    try:
                        conn.execute(
                            """
                            INSERT INTO job_executions(run_id, job_id, scheduled_slot, status, attempt, started_at)
                            VALUES (?, ?, ?, 'running', 1, ?)
                            """,
                            (run_id, jid, slot, now),
                        )
                    except sqlite3.IntegrityError:
                        # Slot already claimed/executed — mathematically prevents duplicate runs
                        continue

                    next_run, _ = compute_next_slot(
                        str(row["schedule_kind"]),
                        str(row["schedule_expr"]),
                        slot,
                        now,
                        missed_policy=str(row["missed_policy"] or "run_once"),
                    )
                    new_run_count = int(row["run_count"] or 0) + 1
                    max_runs = int(row["max_runs"] or 0)
                    new_status = "completed" if (row["schedule_kind"] == "once" or (max_runs > 0 and new_run_count >= max_runs)) else "active"
                    conn.execute(
                        """
                        UPDATE scheduled_jobs SET
                            next_run_at = ?,
                            last_run_at = ?,
                            run_count = ?,
                            status = CASE WHEN ? = 'completed' AND status = 'active' THEN 'active' ELSE status END,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (next_run, now, new_run_count, new_status, now, jid),
                    )
                    d = dict(row)
                    d["_target_final_status"] = new_status
                    try:
                        d["payload"] = json.loads(d.pop("payload_json", "{}"))
                    except Exception:
                        d["payload"] = {}
                    claimed.append((d, slot, run_id))
                conn.commit()
            finally:
                conn.close()
        return claimed

    def _execute_claimed_job(self, job: Dict[str, Any], slot: float, run_id: str) -> Dict[str, Any]:
        jid = job["id"]
        cancel_ev = threading.Event()
        with self._lock:
            self._active_runs[jid] = cancel_ev

        acquired = self._concurrency_sem.acquire(timeout=2.0)
        if not acquired:
            now = time.time()
            with self._lock:
                self._active_runs.pop(jid, None)
                conn = self._connect()
                try:
                    conn.execute("UPDATE job_executions SET status='skipped', finished_at=?, error='Concurrency busy' WHERE run_id=?", (now, run_id))
                    conn.commit()
                finally:
                    conn.close()
            return {"success": False, "skipped": True}

        final_res: Dict[str, Any] = {}
        err_msg = ""
        tokens_used = 0
        try:
            handler = self._handlers.get(job["job_type"])
            if not handler:
                raise RuntimeError(f"No handler registered for job_type={job['job_type']!r}")
            max_attempts = 1 + max(0, int(job.get("max_retries") or 0))
            for attempt in range(1, max_attempts + 1):
                if cancel_ev.is_set() or security_gateway.is_emergency_stopped():
                    err_msg = "Cancelled or Emergency Stopped."
                    break
                ctx = {
                    "job_id": jid,
                    "run_id": run_id,
                    "scheduled_slot": slot,
                    "attempt": attempt,
                    "token_budget": int(job.get("token_budget") or 40000),
                    "timeout_sec": int(job.get("timeout_sec") or 120),
                    "cancel_event": cancel_ev,
                }
                try:
                    out = handler(dict(job.get("payload") or {}), ctx)
                    final_res = out if isinstance(out, dict) else {"success": True, "result": str(out)}
                    tokens_used += int(final_res.get("tokens_used") or 0)
                    if final_res.get("success", True):
                        err_msg = ""
                        break
                    err_msg = str(final_res.get("error") or "Handler returned failure")
                except Exception as exc:
                    err_msg = str(exc)
                if attempt < max_attempts and not cancel_ev.is_set() and not security_gateway.is_emergency_stopped():
                    time.sleep(min(2.0, 0.5 * attempt))

            now = time.time()
            ok_final = bool(final_res.get("success", False)) and not err_msg
            exec_status = "cancelled" if (cancel_ev.is_set() or security_gateway.is_emergency_stopped()) else ("completed" if ok_final else "failed")
            target_job_status = job.get("_target_final_status", "active")
            if exec_status == "cancelled":
                target_job_status = "cancelled"
            elif not ok_final and target_job_status == "completed":
                target_job_status = "failed"

            safe_res = strip_credentials(json.dumps(final_res, default=str))[:2000]
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        "UPDATE job_executions SET status=?, finished_at=?, tokens_used=?, result_preview=?, error=? WHERE run_id=?",
                        (exec_status, now, tokens_used, safe_res[:500], strip_credentials(err_msg)[:400], run_id),
                    )
                    conn.execute(
                        """
                        UPDATE scheduled_jobs SET
                            status = CASE WHEN status IN ('paused','cancelled') THEN status ELSE ? END,
                            last_status = ?,
                            last_result_json = ?,
                            last_error = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (target_job_status, exec_status, safe_res, strip_credentials(err_msg)[:400], now, jid),
                    )
                    conn.commit()
                finally:
                    conn.close()
            self._emit_hud({"type": "phase9_update", "event": "job_finished", "job": self.get_job(jid), "run_id": run_id})
            return {"success": ok_final, "status": exec_status, "result": final_res, "error": err_msg}
        finally:
            self._concurrency_sem.release()
            with self._lock:
                self._active_runs.pop(jid, None)

    def tick_once(self, *, synchronous: bool = False) -> int:
        """Poll due scheduled jobs once. Returns number of jobs dispatched."""
        if security_gateway.is_emergency_stopped():
            return 0
        claimed = self._claim_due_jobs(time.time())
        if not claimed:
            return 0

        for job, slot, run_id in claimed:
            if synchronous:
                self._execute_claimed_job(job, slot, run_id)
            else:
                def _runner(j=job, sl=slot, rid=run_id):
                    try:
                        self._execute_claimed_job(j, sl, rid)
                    finally:
                        with self._lock:
                            self._active_workers.discard(threading.current_thread())

                th = threading.Thread(target=_runner, name=f"jarvis-p9-{job['id']}", daemon=True)
                with self._lock:
                    self._active_workers.add(th)
                th.start()
        return len(claimed)

    def emergency_halt(self) -> None:
        """Called automatically by SecurityGateway Emergency Stop."""
        now = time.time()
        with self._lock:
            for ev in list(self._active_runs.values()):
                ev.set()
            conn = self._connect()
            try:
                conn.execute("UPDATE job_executions SET status='cancelled', finished_at=?, error='Emergency Stop' WHERE status='running'", (now,))
                conn.execute("UPDATE task_checkpoints SET status='cancelled', updated_at=?, last_error='Emergency Stop' WHERE status='running'", (now,))
                conn.commit()
            finally:
                conn.close()
        self._emit_hud({"type": "phase9_update", "event": "emergency_halt"})

    def start(self) -> None:
        self.recover_on_startup()
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stop_event = asyncio.Event()
        self._loop_task = asyncio.create_task(self._run_loop(), name="jarvis-phase9-scheduler")
        logger.info("PersistentAgentScheduler started (interval=%.1fs).", self._interval)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        for ev in list(self._active_runs.values()):
            ev.set()
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        logger.info("PersistentAgentScheduler stopped.")

    async def _run_loop(self) -> None:
        stop_ev = self._stop_event
        while stop_ev is not None and not stop_ev.is_set():
            try:
                await asyncio.to_thread(self.tick_once, synchronous=False)
            except Exception as exc:
                logger.debug("PersistentAgentScheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                continue

    def get_hud_state(self) -> Dict[str, Any]:
        return {
            "jobs": self.list_jobs(limit=25),
            "executions": self.list_executions(limit=20),
            "checkpoints": self.list_checkpoint_tasks(limit=20),
            "active_run_ids": list(self._active_runs.keys()),
            "max_concurrent": self._max_concurrent,
        }


persistent_scheduler = PersistentAgentScheduler()
