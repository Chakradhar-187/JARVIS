"""
JARVIS Phase 9 — ProactiveAssistant, Website Monitor & Non-Interrupting Voice Queue.

Adapted modularly in pure Python from OpenJarvis `ProactiveAgent` (`Apache License 2.0`):
  - Opt-in proactive triggers (daily briefing, Gmail summary, website change monitoring,
    project progress digest, scheduled research summaries)
  - Configurable quiet hours & non-interrupting speech delivery queue
  - Optional Fish Audio announcement synthesis (`settings.FISH_VOICE_ID`)
  - Strict untrusted-data wrapping (`injection_scanner`) & Emergency Stop enforcement
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from ..phase4.assistant.assistant_service import assistant_service
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.injection_scanner import injection_scanner
from ..security.redaction import strip_credentials
from ..security.ssrf import check_ssrf
from ..security.types import SecurityEventType
from ..services.fish_audio_service import fish_audio_service
from .deep_research import _DEFAULT_HEADERS, deep_research_agent
from .scheduler import PHASE9_DB_PATH, persistent_scheduler

logger = logging.getLogger("jarvis.phase9.proactive")

DEFAULT_PROACTIVE_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "opt_in": {
        "daily_briefing": False,
        "reminder_summaries": True,
        "gmail_summaries": False,
        "website_monitoring": True,
        "project_summaries": False,
        "scheduled_research": True,
        "voice_announcements": True,
    },
    "quiet_hours": {
        "enabled": False,
        "start": "22:00",
        "end": "07:00",
    },
}


def _in_quiet_hours(now_dt: datetime, qcfg: Dict[str, Any]) -> bool:
    if not qcfg.get("enabled"):
        return False
    try:
        sh, sm = (int(x) for x in str(qcfg.get("start") or "22:00").split(":"))
        eh, em = (int(x) for x in str(qcfg.get("end") or "07:00").split(":"))
    except Exception:
        return False
    cur_m = now_dt.hour * 60 + now_dt.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m <= end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


class ProactiveAssistant:
    """Opt-in proactive assistant managing briefings, monitors, and quiet-hour voice queue."""

    def __init__(self, db_path: str = PHASE9_DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._init_done = False
        self._speech_busy: bool = False
        self._ws_broadcaster: Optional[Callable[[Dict[str, Any]], Any]] = None
        self._register_scheduler_handlers()

    def _register_scheduler_handlers(self) -> None:
        persistent_scheduler.register_handler("reminder", self._handle_reminder_job)
        persistent_scheduler.register_handler("briefing", self._handle_briefing_job)
        persistent_scheduler.register_handler("gmail_summary", self._handle_gmail_job)
        persistent_scheduler.register_handler("website_monitor", self._handle_monitor_job)
        persistent_scheduler.register_handler("research", self._handle_research_job)
        persistent_scheduler.register_handler("project_summary", self._handle_project_job)

    def set_broadcaster(self, fn: Optional[Callable[[Dict[str, Any]], Any]]) -> None:
        self._ws_broadcaster = fn

    def set_speech_busy(self, busy: bool) -> Dict[str, Any]:
        """Track whether JARVIS/user audio turn is currently active so notifications don't interrupt."""
        with self._lock:
            self._speech_busy = bool(busy)
        delivered = []
        if not busy and not security_gateway.is_emergency_stopped():
            delivered = self.flush_pending_voice_queue()
        return {"speech_busy": self._speech_busy, "flushed_count": len(delivered), "delivered": delivered}

    def is_speech_busy(self) -> bool:
        with self._lock:
            return self._speech_busy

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
                CREATE TABLE IF NOT EXISTS proactive_config (
                    key        TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS website_monitors (
                    id              TEXT PRIMARY KEY,
                    name            TEXT NOT NULL,
                    url             TEXT NOT NULL,
                    allow_loopback  INTEGER NOT NULL DEFAULT 0,
                    interval_sec    INTEGER NOT NULL DEFAULT 300,
                    enabled         INTEGER NOT NULL DEFAULT 1,
                    last_hash       TEXT NOT NULL DEFAULT '',
                    last_excerpt    TEXT NOT NULL DEFAULT '',
                    last_checked_at REAL,
                    last_change_at  REAL,
                    change_count    INTEGER NOT NULL DEFAULT 0,
                    last_diff       TEXT NOT NULL DEFAULT '',
                    created_at      REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS proactive_notifications (
                    id              TEXT PRIMARY KEY,
                    category        TEXT NOT NULL,
                    title           TEXT NOT NULL,
                    message         TEXT NOT NULL,
                    announce_voice  INTEGER NOT NULL DEFAULT 1,
                    status          TEXT NOT NULL DEFAULT 'queued',
                    priority        TEXT NOT NULL DEFAULT 'normal',
                    created_at      REAL NOT NULL,
                    delivered_at    REAL
                )
                """
            )
            conn.commit()
            self._init_done = True

    # ------------------------------------------------------------------
    # Opt-in & Quiet Hours Configuration
    # ------------------------------------------------------------------

    def get_config(self) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT value_json FROM proactive_config WHERE key='settings'").fetchone()
            cfg = json.loads(json.dumps(DEFAULT_PROACTIVE_CONFIG))
            if row:
                stored = json.loads(row["value_json"])
                if isinstance(stored, dict):
                    cfg["enabled"] = bool(stored.get("enabled", cfg["enabled"]))
                    if isinstance(stored.get("opt_in"), dict):
                        cfg["opt_in"].update({k: bool(v) for k, v in stored["opt_in"].items() if k in cfg["opt_in"]})
                    if isinstance(stored.get("quiet_hours"), dict):
                        cfg["quiet_hours"].update(stored["quiet_hours"])
            cfg["speech_busy"] = self.is_speech_busy()
            cfg["in_quiet_hours_now"] = _in_quiet_hours(datetime.now(), cfg["quiet_hours"])
            return cfg
        finally:
            conn.close()

    def update_config(
        self,
        *,
        enabled: Optional[bool] = None,
        opt_in: Optional[Dict[str, bool]] = None,
        quiet_hours: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        cur = self.get_config()
        if enabled is not None:
            cur["enabled"] = bool(enabled)
        if opt_in:
            for k, v in opt_in.items():
                if k in cur["opt_in"]:
                    cur["opt_in"][k] = bool(v)
        if quiet_hours:
            for k in ("enabled", "start", "end"):
                if k in quiet_hours:
                    cur["quiet_hours"][k] = quiet_hours[k]
        save_obj = {"enabled": cur["enabled"], "opt_in": cur["opt_in"], "quiet_hours": cur["quiet_hours"]}
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO proactive_config(key, value_json) VALUES ('settings', ?)",
                    (json.dumps(save_obj),),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_config()

    # ------------------------------------------------------------------
    # Non-Interrupting Notification & Voice Announcement Queue
    # ------------------------------------------------------------------

    def _emit_ws(self, payload: Dict[str, Any]) -> None:
        cb = self._ws_broadcaster
        if cb:
            try:
                cb(payload)
            except Exception as exc:
                logger.debug("Proactive WS emit failed: %s", exc)

    def _synthesize_fish_audio_b64(self, text: str) -> str:
        if not text:
            return ""
        import base64
        if fish_audio_service.is_available:
            try:
                loop = asyncio.new_event_loop()
                try:
                    audio_bytes = loop.run_until_complete(fish_audio_service.generate_speech(text))
                finally:
                    loop.close()
                if audio_bytes:
                    return base64.b64encode(audio_bytes).decode("utf-8")
            except Exception as exc:
                logger.debug("Proactive Fish Audio synthesis skipped: %s", exc)
        # Secondary offline fallback: Windows SAPI5 WAV (only if Fish Audio unavailable/failed)
        try:
            from ..phase10.offline import offline_intelligence

            wav_bytes = offline_intelligence.synthesize_offline_tts_wav(text)
            if wav_bytes:
                return base64.b64encode(wav_bytes).decode("utf-8")
        except Exception as exc2:
            logger.debug("Proactive offline SAPI5 fallback skipped: %s", exc2)
        return ""

    def enqueue_notification(
        self,
        *,
        category: str,
        title: str,
        message: str,
        announce_voice: bool = True,
        priority: str = "normal",
        synthesize_audio: bool = False,
        now_dt: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Queue or immediately deliver proactive alert without interrupting speech."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active."}

        cfg = self.get_config()
        quiet_now = _in_quiet_hours(now_dt or datetime.now(), cfg["quiet_hours"])
        eff_voice = bool(announce_voice and cfg["opt_in"].get("voice_announcements", True) and not quiet_now)
        busy = self.is_speech_busy()

        nid = f"notif_{uuid.uuid4().hex[:8]}"
        now = time.time()
        safe_msg = strip_credentials(str(message or ""))[:1200]
        safe_title = strip_credentials(str(title or ""))[:180]
        status = "queued" if (busy or quiet_now) else "delivered"
        deliv_at = None if status == "queued" else now

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO proactive_notifications(
                        id, category, title, message, announce_voice, status, priority, created_at, delivered_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (nid, str(category)[:40], safe_title, safe_msg, 1 if eff_voice else 0, status, priority, now, deliv_at),
                )
                conn.commit()
            finally:
                conn.close()

        item = {
            "id": nid,
            "category": category,
            "title": safe_title,
            "message": safe_msg,
            "announce_voice": eff_voice,
            "status": status,
            "priority": priority,
            "quiet_suppressed": quiet_now,
            "deferred_for_speech": busy,
            "created_at": now,
        }
        if status == "delivered":
            audio_b64 = self._synthesize_fish_audio_b64(safe_msg) if (eff_voice and synthesize_audio) else ""
            self._emit_ws(
                {
                    "type": "proactive_notification",
                    "notification": item,
                    "speech_response": safe_msg if eff_voice else "",
                    "audio_b64": audio_b64,
                }
            )
        else:
            # Broadcast silent queued indicator so HUD lists queued items without speaking over user
            self._emit_ws({"type": "proactive_queued", "notification": item})
        return {"success": True, "notification": item, "speech_response": safe_msg}

    def flush_pending_voice_queue(self, *, synthesize_audio: bool = False) -> List[Dict[str, Any]]:
        """Deliver queued notifications once active speech finishes and outside quiet hours."""
        if security_gateway.is_emergency_stopped() or self.is_speech_busy():
            return []
        cfg = self.get_config()
        if _in_quiet_hours(datetime.now(), cfg["quiet_hours"]):
            return []

        delivered: List[Dict[str, Any]] = []
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM proactive_notifications WHERE status='queued' ORDER BY created_at ASC LIMIT 10"
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE proactive_notifications SET status='delivered', delivered_at=? WHERE id=?",
                        (now, row["id"]),
                    )
                    item = dict(row)
                    item["status"] = "delivered"
                    item["announce_voice"] = bool(item.get("announce_voice"))
                    delivered.append(item)
                conn.commit()
            finally:
                conn.close()

        for item in delivered:
            eff_voice = bool(item["announce_voice"] and cfg["opt_in"].get("voice_announcements", True))
            audio_b64 = self._synthesize_fish_audio_b64(item["message"]) if (eff_voice and synthesize_audio) else ""
            self._emit_ws(
                {
                    "type": "proactive_notification",
                    "notification": item,
                    "speech_response": item["message"] if eff_voice else "",
                    "audio_b64": audio_b64,
                }
            )
        return delivered

    def list_notifications(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM proactive_notifications WHERE status != 'dismissed' ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["announce_voice"] = bool(d.get("announce_voice"))
                out.append(d)
            return out
        finally:
            conn.close()

    def dismiss_notification(self, notif_id: str) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("UPDATE proactive_notifications SET status='dismissed' WHERE id=?", (notif_id,))
                conn.commit()
            finally:
                conn.close()
        return {"success": True, "id": notif_id}

    # ------------------------------------------------------------------
    # Website Monitor (SSRF-Gated, Diff-Detecting)
    # ------------------------------------------------------------------

    def add_website_monitor(
        self,
        *,
        name: str,
        url: str,
        interval_sec: int = 300,
        allow_loopback: bool = False,
        schedule_job: bool = False,
    ) -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Blocked: Emergency Stop is active."}

        clean_url = str(url or "").strip()
        pu = urlparse(clean_url)
        if not allow_loopback:
            ssrf_err = check_ssrf(clean_url)
            if ssrf_err:
                return {"success": False, "blocked": True, "error": f"Blocked by SSRF policy: {ssrf_err}"}
        else:
            if (pu.scheme or "").lower() not in ("http", "https") or (pu.hostname or "").lower() not in ("127.0.0.1", "localhost"):
                ssrf_err = check_ssrf(clean_url)
                if ssrf_err:
                    return {"success": False, "blocked": True, "error": f"Blocked by SSRF policy: {ssrf_err}"}

        mid = f"mon_{uuid.uuid4().hex[:8]}"
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO website_monitors(
                        id, name, url, allow_loopback, interval_sec, enabled, created_at
                    ) VALUES (?,?,?,?,?,1,?)
                    """,
                    (mid, str(name or clean_url)[:120], clean_url, 1 if allow_loopback else 0, max(10, int(interval_sec or 300)), now),
                )
                conn.commit()
            finally:
                conn.close()

        # Baseline fetch right away
        check_res = self.check_website_monitor(mid)
        job_info = None
        if schedule_job:
            sched = persistent_scheduler.schedule_job(
                name=f"Monitor: {name}",
                job_type="website_monitor",
                payload={"monitor_id": mid},
                schedule_kind="interval",
                schedule_expr=str(max(10, int(interval_sec or 300))),
                created_by="proactive_assistant",
            )
            job_info = sched.get("job")

        return {
            "success": True,
            "monitor": self.get_website_monitor(mid),
            "baseline_check": check_res,
            "scheduled_job": job_info,
            "speech_response": f"Monitoring '{name}' cleanly, sir.",
        }

    def get_website_monitor(self, monitor_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM website_monitors WHERE id=?", (monitor_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_website_monitors(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM website_monitors ORDER BY created_at DESC").fetchall()]
        finally:
            conn.close()

    def check_website_monitor(self, monitor_id: str) -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Emergency Stop is active."}

        mon = self.get_website_monitor(monitor_id)
        if not mon or not mon.get("enabled"):
            return {"success": False, "error": f"Monitor '{monitor_id}' not found or disabled."}

        url = mon["url"]
        allow_lb = bool(mon.get("allow_loopback"))
        if not allow_lb:
            ssrf_err = check_ssrf(url)
            if ssrf_err:
                return {"success": False, "blocked": True, "error": ssrf_err}

        try:
            with httpx.Client(timeout=10.0, headers=_DEFAULT_HEADERS, follow_redirects=False) as client:
                r = client.get(url)
                r.raise_for_status()
                raw_txt = r.text
        except Exception as exc:
            return {"success": False, "error": f"Fetch error: {exc}"}

        ctype = r.headers.get("content-type", "").lower()
        if "html" in ctype or "<html" in raw_txt[:250].lower():
            soup = BeautifulSoup(raw_txt, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            norm_txt = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
        else:
            norm_txt = strip_credentials(raw_txt).strip()

        scan = injection_scanner.wrap_untrusted(f"monitor:{mon['name']}", norm_txt[:8000])
        safe_txt = strip_credentials(scan["wrapped_text"] if not scan["clean"] else norm_txt[:8000])
        digest = hashlib.sha256(norm_txt.encode("utf-8", errors="ignore")).hexdigest()
        now = time.time()

        prev_hash = mon.get("last_hash") or ""
        prev_excerpt = mon.get("last_excerpt") or ""
        changed = bool(prev_hash and prev_hash != digest)
        diff_summary = ""
        if changed:
            diff_lines = [
                ln for ln in difflib.unified_diff(prev_excerpt.splitlines()[:40], safe_txt.splitlines()[:40], lineterm="", n=1)
                if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
            ]
            diff_summary = " | ".join(diff_lines[:6])[:400] or "Page content changed."

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE website_monitors SET
                        last_hash = ?,
                        last_excerpt = ?,
                        last_checked_at = ?,
                        last_change_at = CASE WHEN ? THEN ? ELSE last_change_at END,
                        change_count = change_count + CASE WHEN ? THEN 1 ELSE 0 END,
                        last_diff = CASE WHEN ? THEN ? ELSE last_diff END
                    WHERE id = ?
                    """,
                    (digest, safe_txt[:2000], now, 1 if changed else 0, now, 1 if changed else 0, 1 if changed else 0, diff_summary, monitor_id),
                )
                conn.commit()
            finally:
                conn.close()

        if changed:
            msg = f"Update detected on monitored site '{mon['name']}': {diff_summary}"
            self.enqueue_notification(
                category="website_monitor",
                title=f"Change detected: {mon['name']}",
                message=msg,
                announce_voice=True,
                priority="high",
            )
            audit_logger.log_event(
                SecurityEventType.TOOL_EXECUTED,
                source="phase9_proactive",
                action="website_monitor_change",
                status="ok",
                content_preview=f"monitor={mon['name']} hash={digest[:10]}",
            )
        return {
            "success": True,
            "monitor_id": monitor_id,
            "changed": changed,
            "baseline": not bool(prev_hash),
            "hash": digest,
            "diff": diff_summary,
        }

    # ------------------------------------------------------------------
    # Briefings, Gmail Summary, Project Digest & Scheduler Callbacks
    # ------------------------------------------------------------------

    def generate_daily_briefing(
        self,
        *,
        include_gmail: Optional[bool] = None,
        announce: bool = True,
    ) -> Dict[str, Any]:
        """Compile morning/daily briefing across tasks, reminders, schedules, projects & optional Gmail."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active."}

        cfg = self.get_config()
        now_local = datetime.now()
        tasks_res = assistant_service.list_tasks(include_done=False)
        rems_res = assistant_service.list_reminders(include_done=False)
        t_cnt = len(tasks_res.get("tasks") or [])
        r_cnt = len(rems_res.get("reminders") or [])
        jobs = persistent_scheduler.list_jobs(status="active")

        parts = [
            f"Good {'morning' if now_local.hour < 12 else ('afternoon' if now_local.hour < 17 else 'evening')}, sir. "
            f"It is {now_local.strftime('%I:%M %p')}.",
            f"You have {t_cnt} pending task(s), {r_cnt} upcoming reminder(s), and {len(jobs)} active scheduled agent job(s).",
        ]

        gmail_summary = None
        use_gmail = include_gmail if include_gmail is not None else bool(cfg["opt_in"].get("gmail_summaries"))
        if use_gmail:
            gmail_summary = self.check_gmail_summary(announce=False)
            if gmail_summary.get("success"):
                parts.append(gmail_summary.get("summary", ""))

        if cfg["opt_in"].get("project_summaries"):
            proj = self.summarize_project_progress(announce=False)
            if proj.get("summary"):
                parts.append(proj["summary"])

        briefing_text = " ".join(p for p in parts if p).strip()
        if announce:
            self.enqueue_notification(
                category="daily_briefing",
                title="Daily Briefing",
                message=briefing_text,
                announce_voice=True,
            )
        return {
            "success": True,
            "summary": briefing_text,
            "pending_tasks": t_cnt,
            "pending_reminders": r_cnt,
            "active_scheduled_jobs": len(jobs),
            "gmail": gmail_summary,
            "speech_response": briefing_text,
        }

    def check_gmail_summary(self, *, max_results: int = 5, announce: bool = True) -> Dict[str, Any]:
        """Read-only Gmail inbox digest treating external senders/subjects as untrusted data."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active."}

        from ..automation.gmail_service import gmail_service

        status = gmail_service.get_auth_status()
        if not status.get("authorized"):
            return {
                "success": False,
                "authorized": False,
                "summary": "Gmail inbox is not currently authorized.",
                "speech_response": status.get("auth_error") or "Gmail is not authorized yet, sir.",
            }
        inbox = gmail_service.get_unread_emails(max_results=max_results, unread_only=False)
        if not inbox.get("success"):
            return {"success": False, "summary": inbox.get("speech_response", "Gmail check failed."), **inbox}

        emails = inbox.get("emails") or []
        unread_cnt = int(inbox.get("unread_count") or 0)
        safe_items = []
        for e in emails[:3]:
            subj = strip_credentials(str(e.get("subject") or "(No subject)"))
            snd = strip_credentials(str(e.get("from") or "Unknown"))
            scan = injection_scanner.wrap_untrusted(f"gmail:{snd[:40]}", subj)
            safe_subj = scan["wrapped_text"] if not scan["clean"] else subj
            safe_items.append(f"{snd.split('<')[0].strip()} — {safe_subj[:90]}")

        summary = (
            f"Gmail update for {status.get('user_email') or 'your account'}: {len(emails)} recent email(s), {unread_cnt} unread. "
            + ("; ".join(safe_items) if safe_items else "")
        ).strip()
        if announce and unread_cnt > 0:
            self.enqueue_notification(category="gmail_summary", title="Gmail Inbox Summary", message=summary, announce_voice=True)
        return {"success": True, "authorized": True, "unread_count": unread_cnt, "emails": emails, "summary": summary, "speech_response": summary}

    def summarize_project_progress(self, *, announce: bool = False) -> Dict[str, Any]:
        """Summarize active/recent Phase 6 engineering tasks and Phase 8 telemetry."""
        from ..phase6.agent_engine import dev_manager
        from ..phase8.trace_store import trace_store

        st = dev_manager.get_status()
        tel = trace_store.get_telemetry_summary().get("totals", {})
        active = st.get("active_task")
        recent = st.get("recent_tasks") or []
        if active:
            msg = f"Active engineering task '{active.get('goal', '')[:60]}' is {active.get('status')} (turn {active.get('turn')}/{active.get('max_turns')})."
        elif recent:
            last = recent[0]
            msg = f"Latest project task finished with status '{last.get('status')}' ({len(last.get('changed_files') or [])} files). Cumulative completed traces: {tel.get('completed', 0)}."
        else:
            msg = f"No recent autonomous coding tasks. Telemetry shows {tel.get('completed', 0)} completed trace(s)."
        if announce:
            self.enqueue_notification(category="project_summary", title="Project Progress", message=msg, announce_voice=True)
        return {"success": True, "summary": msg, "dev_status": st, "telemetry": tel, "speech_response": msg}

    # --- Scheduler Job Handlers ---

    def _handle_reminder_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        title = str(payload.get("title") or "Scheduled Reminder")
        msg = str(payload.get("message") or f"Reminder due now, sir: {title}.")
        self.enqueue_notification(category="reminder", title=title, message=msg, announce_voice=True, priority="high")
        return {"success": True, "delivered": title}

    def _handle_briefing_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        return self.generate_daily_briefing(include_gmail=payload.get("include_gmail"), announce=True)

    def _handle_gmail_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        return self.check_gmail_summary(max_results=int(payload.get("max_results") or 5), announce=True)

    def _handle_monitor_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        mid = str(payload.get("monitor_id") or "")
        if mid:
            return self.check_website_monitor(mid)
        results = [self.check_website_monitor(m["id"]) for m in self.list_website_monitors() if m.get("enabled")]
        return {"success": True, "checked": len(results), "results": results}

    def _handle_research_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        topic = str(payload.get("topic") or "")
        res = deep_research_agent.run_research(
            topic,
            seed_urls=payload.get("seed_urls"),
            allow_loopback_sources=bool(payload.get("allow_loopback_sources", False)),
            max_sources=int(payload.get("max_sources") or 5),
            generate_pdf=bool(payload.get("generate_pdf", False)),
            source="scheduled_research",
        )
        if res.get("success"):
            self.enqueue_notification(
                category="scheduled_research",
                title=f"Research Ready: {topic[:60]}",
                message=str(res.get("summary") or f"Scheduled research on '{topic}' is ready, sir."),
                announce_voice=True,
            )
        return res

    def _handle_project_job(self, payload: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
        return self.summarize_project_progress(announce=True)


proactive_assistant = ProactiveAssistant()
