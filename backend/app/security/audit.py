"""
Hash-Chained SQLite Audit Logger — tamper-evident, thread-safe, credential-free security ledger.

Adapted in pure Python from OpenJarvis `security/audit.py`,
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ..config import settings
from .redaction import sanitize_for_audit, strip_credentials
from .types import ScanFinding, SecurityEvent, SecurityEventType


def _db_locked(func):
    """Serialize SQLite access across FastAPI worker and background automation threads."""

    @wraps(func)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return func(self, *args, **kwargs)

    return wrapped


class AuditLogger:
    """Append-only SQLite audit log protected by a SHA-256 hash chain."""

    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._db_path = Path(db_path) if db_path else Path(settings.AUDIT_DB_PATH)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS security_events (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp       TEXT NOT NULL,
                event_type      TEXT NOT NULL,
                source          TEXT NOT NULL DEFAULT 'system',
                actor           TEXT NOT NULL DEFAULT 'jarvis',
                action          TEXT NOT NULL DEFAULT '',
                status          TEXT NOT NULL DEFAULT '',
                findings_json   TEXT NOT NULL DEFAULT '[]',
                content_preview TEXT NOT NULL DEFAULT '',
                action_taken    TEXT NOT NULL DEFAULT '',
                metadata_json   TEXT NOT NULL DEFAULT '{}',
                row_hash        TEXT NOT NULL DEFAULT '',
                prev_hash       TEXT NOT NULL DEFAULT ''
            )
            """
        )
        self._conn.commit()
        self._ensure_columns()

    @_db_locked
    def _ensure_columns(self) -> None:
        columns = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(security_events)").fetchall()
        }
        expected = {
            "source": "TEXT NOT NULL DEFAULT 'system'",
            "actor": "TEXT NOT NULL DEFAULT 'jarvis'",
            "action": "TEXT NOT NULL DEFAULT ''",
            "status": "TEXT NOT NULL DEFAULT ''",
            "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
            "row_hash": "TEXT NOT NULL DEFAULT ''",
            "prev_hash": "TEXT NOT NULL DEFAULT ''",
        }
        for col, ddl in expected.items():
            if col not in columns:
                self._conn.execute(f"ALTER TABLE security_events ADD COLUMN {col} {ddl}")
        self._conn.commit()

    @staticmethod
    def _compute_row_hash(
        prev_hash: str,
        ts_str: str,
        event_type: str,
        source: str,
        actor: str,
        action: str,
        status: str,
        findings_json: str,
        preview: str,
        action_taken: str,
        metadata_json: str,
    ) -> str:
        payload = (
            f"{prev_hash}|{ts_str}|{event_type}|{source}|{actor}|{action}|"
            f"{status}|{findings_json}|{preview}|{action_taken}|{metadata_json}"
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @_db_locked
    def tail_hash(self) -> str:
        row = self._conn.execute(
            "SELECT row_hash FROM security_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row[0] if row and row[0] else ""

    @_db_locked
    def log_event(
        self,
        event_type: Union[SecurityEventType, str],
        *,
        source: str = "system",
        actor: str = "jarvis",
        action: str = "",
        status: str = "",
        findings: Optional[List[ScanFinding]] = None,
        content_preview: str = "",
        action_taken: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        timestamp: Optional[float] = None,
    ) -> int:
        etype = event_type.value if isinstance(event_type, SecurityEventType) else str(event_type)
        ts_val = round(float(timestamp if timestamp is not None else time.time()), 6)
        ts_str = f"{ts_val:.6f}"

        clean_findings = []
        for f in (findings or []):
            clean_findings.append(
                {
                    "pattern": strip_credentials(f.pattern_name),
                    "threat": f.threat_level.value,
                    "description": strip_credentials(f.description),
                }
            )
        findings_json = json.dumps(clean_findings, sort_keys=True)
        clean_preview = strip_credentials(str(content_preview or ""))[:300]
        clean_action_taken = strip_credentials(str(action_taken or ""))[:200]
        clean_action = strip_credentials(str(action or ""))[:120]
        clean_source = strip_credentials(str(source or "system"))[:60]
        clean_actor = strip_credentials(str(actor or "jarvis"))[:60]
        clean_status = strip_credentials(str(status or ""))[:40]
        sanitized_meta = sanitize_for_audit(metadata or {})
        metadata_json = json.dumps(sanitized_meta, sort_keys=True, default=str)

        prev_hash = self.tail_hash()
        row_hash = self._compute_row_hash(
            prev_hash,
            ts_str,
            etype,
            clean_source,
            clean_actor,
            clean_action,
            clean_status,
            findings_json,
            clean_preview,
            clean_action_taken,
            metadata_json,
        )

        cur = self._conn.execute(
            """
            INSERT INTO security_events (
                timestamp, event_type, source, actor, action, status,
                findings_json, content_preview, action_taken, metadata_json,
                row_hash, prev_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts_str,
                etype,
                clean_source,
                clean_actor,
                clean_action,
                clean_status,
                findings_json,
                clean_preview,
                clean_action_taken,
                metadata_json,
                row_hash,
                prev_hash,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def log(self, event: SecurityEvent) -> int:
        try:
            meta = json.loads(event.metadata_json) if event.metadata_json else {}
        except Exception:
            meta = {}
        return self.log_event(
            event.event_type,
            source=event.source,
            actor=event.actor,
            action=event.action,
            status=event.status,
            findings=event.findings,
            content_preview=event.content_preview,
            action_taken=event.action_taken,
            metadata=meta,
            timestamp=event.timestamp,
        )

    @_db_locked
    def verify_chain(self) -> Tuple[bool, Optional[int]]:
        """Verify integrity of the entire SHA-256 hash chain."""
        rows = self._conn.execute(
            """
            SELECT id, timestamp, event_type, source, actor, action, status,
                   findings_json, content_preview, action_taken, metadata_json,
                   row_hash, prev_hash
            FROM security_events
            ORDER BY id ASC
            """
        ).fetchall()

        expected_prev = ""
        for row in rows:
            (
                rid,
                ts_raw,
                etype,
                source,
                actor,
                action,
                status,
                fj,
                preview,
                action_taken,
                meta_json,
                stored_hash,
                stored_prev,
            ) = row
            if not stored_hash:
                continue
            if stored_prev != expected_prev:
                return False, rid
            ts_str = str(ts_raw)
            computed = self._compute_row_hash(
                stored_prev,
                ts_str,
                etype,
                source or "",
                actor or "",
                action or "",
                status or "",
                fj or "[]",
                preview or "",
                action_taken or "",
                meta_json or "{}",
            )
            if computed != stored_hash:
                return False, rid
            expected_prev = stored_hash
        return True, None

    @_db_locked
    def list_recent(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, timestamp, event_type, source, actor, action, status,
                   content_preview, action_taken, metadata_json, row_hash, prev_hash
            FROM security_events
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, min(limit, 200)),),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r[0],
                    "timestamp": r[1],
                    "event_type": r[2],
                    "source": r[3],
                    "actor": r[4],
                    "action": r[5],
                    "status": r[6],
                    "content_preview": r[7],
                    "action_taken": r[8],
                    "metadata": json.loads(r[9]) if r[9] else {},
                    "row_hash": r[10],
                    "prev_hash": r[11],
                }
            )
        return out

    @_db_locked
    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM security_events").fetchone()
        return int(row[0]) if row else 0

    @_db_locked
    def close(self) -> None:
        try:
            if getattr(self, "_conn", None) is not None:
                self._conn.close()
                self._conn = None
        except Exception:
            pass


import atexit as _atexit

audit_logger = AuditLogger()
_atexit.register(audit_logger.close)

__all__ = ["AuditLogger", "audit_logger"]
