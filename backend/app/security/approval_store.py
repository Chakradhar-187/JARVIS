"""
Tiered Action-Bound ApprovalStore — SQLite-backed expiring approval gate & permission memory.

Adapted in pure Python from OpenJarvis `tools/approval_store.py`,
licensed under the Apache License, Version 2.0, and extended with
cryptographic action-bound fingerprints, short-lived TTL expiration,
Emergency Stop bulk cancellation, and single-use execution consumption.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from ..config import settings
from .redaction import sanitize_for_audit, strip_credentials

DECISION_ALWAYS_APPROVE = "always_approve"
DECISION_ALWAYS_DENY = "always_deny"
DECISION_ASK = "ask"

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_EXPIRED = "expired"
STATUS_EXECUTED = "executed"
STATUS_CANCELLED = "cancelled"

TIER_TRIVIAL = "trivial"
TIER_LOW = "low"
TIER_MEDIUM = "medium"
TIER_HIGH = "high"


def compute_action_fingerprint(action_type: str, params: Optional[Dict[str, Any]]) -> str:
    """
    Compute a deterministic SHA-256 fingerprint binding an approval token to its exact
    action type and normalized parameters, preventing token replay on different actions.
    """
    sanitized = sanitize_for_audit(params or {})
    canonical = json.dumps(
        {"action_type": str(action_type).strip().lower(), "params": sanitized},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


@dataclass
class PendingApproval:
    id: str
    action_type: str
    description: str
    payload: Dict[str, Any]
    permission_key: str
    action_fingerprint: str
    tier: str
    source: str
    status: str = STATUS_PENDING
    created_at: str = ""
    expires_at: str = ""
    decision_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "action_type": self.action_type,
            "description": self.description,
            "payload": self.payload,
            "permission_key": self.permission_key,
            "action_fingerprint": self.action_fingerprint,
            "tier": self.tier,
            "source": self.source,
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "decision_at": self.decision_at,
        }

    @classmethod
    def from_row(cls, row: tuple) -> PendingApproval:
        (
            id_,
            action_type,
            description,
            payload_json,
            permission_key,
            action_fingerprint,
            tier,
            source,
            status,
            created_at,
            expires_at,
            decision_at,
        ) = row
        return cls(
            id=id_,
            action_type=action_type,
            description=description,
            payload=json.loads(payload_json) if payload_json else {},
            permission_key=permission_key,
            action_fingerprint=action_fingerprint,
            tier=tier,
            source=source or "system",
            status=status,
            created_at=created_at or "",
            expires_at=expires_at or "",
            decision_at=decision_at,
        )


@dataclass
class PermissionRule:
    permission_key: str
    decision: str
    times_approved: int = 0
    times_denied: int = 0
    last_updated: str = ""
    notes: str = ""

    @classmethod
    def from_row(cls, row: tuple) -> PermissionRule:
        pk, dec, ta, td, lu, notes = row
        return cls(
            permission_key=pk,
            decision=dec,
            times_approved=ta,
            times_denied=td,
            last_updated=lu or "",
            notes=notes or "",
        )


class ApprovalStore:
    """Thread-safe SQLite store for action-bound expiring approvals."""

    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._db_path = Path(db_path) if db_path else Path(settings.APPROVALS_DB_PATH)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path), check_same_thread=False, timeout=30.0
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout = 30000")
        self._create_tables()

    def _create_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS pending_actions (
                    id                 TEXT PRIMARY KEY,
                    action_type        TEXT NOT NULL,
                    description        TEXT NOT NULL,
                    payload            TEXT NOT NULL,
                    permission_key     TEXT NOT NULL,
                    action_fingerprint TEXT NOT NULL,
                    tier               TEXT NOT NULL,
                    source             TEXT NOT NULL DEFAULT 'system',
                    status             TEXT NOT NULL DEFAULT 'pending',
                    created_at         TEXT NOT NULL,
                    expires_at         TEXT NOT NULL,
                    decision_at        TEXT
                );

                CREATE TABLE IF NOT EXISTS permission_memory (
                    permission_key TEXT PRIMARY KEY,
                    decision       TEXT NOT NULL,
                    times_approved INTEGER NOT NULL DEFAULT 0,
                    times_denied   INTEGER NOT NULL DEFAULT 0,
                    last_updated   TEXT NOT NULL,
                    notes          TEXT NOT NULL DEFAULT ''
                );
                """
            )
            self._conn.commit()

    def queue_action(
        self,
        action_type: str,
        description: str,
        payload: Dict[str, Any],
        permission_key: str,
        tier: str,
        *,
        source: str = "system",
        ttl_seconds: Optional[int] = None,
        action_fingerprint: str = "",
    ) -> PendingApproval:
        with self._lock:
            self.expire_stale()
            now = datetime.now(timezone.utc)
            ttl = ttl_seconds if ttl_seconds is not None else settings.APPROVAL_TTL_SECONDS
            clean_payload = sanitize_for_audit(payload or {})
            fp = action_fingerprint or compute_action_fingerprint(action_type, payload or {})
            clean_desc = strip_credentials(description)[:280]
            action = PendingApproval(
                id=uuid.uuid4().hex[:12],
                action_type=action_type,
                description=clean_desc,
                payload=clean_payload,
                permission_key=permission_key,
                action_fingerprint=fp,
                tier=tier,
                source=source,
                status=STATUS_PENDING,
                created_at=now.isoformat(),
                expires_at=(now + timedelta(seconds=float(ttl))).isoformat(),
            )
            self._conn.execute(
                """
                INSERT INTO pending_actions (
                    id, action_type, description, payload, permission_key,
                    action_fingerprint, tier, source, status, created_at,
                    expires_at, decision_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action.id,
                    action.action_type,
                    action.description,
                    json.dumps(action.payload, default=str),
                    action.permission_key,
                    action.action_fingerprint,
                    action.tier,
                    action.source,
                    action.status,
                    action.created_at,
                    action.expires_at,
                    None,
                ),
            )
            self._conn.commit()
            return action

    def get_action(self, action_id: str) -> Optional[PendingApproval]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, action_type, description, payload, permission_key,
                       action_fingerprint, tier, source, status, created_at,
                       expires_at, decision_at
                FROM pending_actions WHERE id = ?
                """,
                (action_id,),
            ).fetchone()
            return PendingApproval.from_row(row) if row else None

    def list_pending(self) -> List[PendingApproval]:
        with self._lock:
            self.expire_stale()
            rows = self._conn.execute(
                """
                SELECT id, action_type, description, payload, permission_key,
                       action_fingerprint, tier, source, status, created_at,
                       expires_at, decision_at
                FROM pending_actions
                WHERE status = ?
                ORDER BY created_at DESC
                """,
                (STATUS_PENDING,),
            ).fetchall()
            return [PendingApproval.from_row(r) for r in rows]

    def expire_stale(self) -> List[PendingApproval]:
        with self._lock:
            now = datetime.now(timezone.utc)
            now_iso = now.isoformat()
            rows = self._conn.execute(
                """
                SELECT id, action_type, description, payload, permission_key,
                       action_fingerprint, tier, source, status, created_at,
                       expires_at, decision_at
                FROM pending_actions
                WHERE status = ?
                """,
                (STATUS_PENDING,),
            ).fetchall()
            expired: List[PendingApproval] = []
            for r in rows:
                item = PendingApproval.from_row(r)
                try:
                    exp_dt = datetime.fromisoformat(item.expires_at)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    is_exp = exp_dt <= now
                except Exception:
                    is_exp = True
                if is_exp:
                    self._conn.execute(
                        "UPDATE pending_actions SET status = ?, decision_at = ? WHERE id = ? AND status = ?",
                        (STATUS_EXPIRED, now_iso, item.id, STATUS_PENDING),
                    )
                    item.status = STATUS_EXPIRED
                    expired.append(item)
            if expired:
                self._conn.commit()
            return expired

    def decide(
        self,
        action_id: str,
        decision: str,
        *,
        always: bool = False,
        expected_action_type: Optional[str] = None,
        expected_fingerprint: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            self.expire_stale()
            action = self.get_action(action_id)
            if not action:
                return {"ok": False, "reason": "not_found", "status": "not_found"}

            if action.status != STATUS_PENDING:
                return {
                    "ok": False,
                    "reason": f"already_{action.status}",
                    "status": action.status,
                    "action": action,
                }

            if expected_action_type and action.action_type != expected_action_type:
                return {
                    "ok": False,
                    "reason": "action_type_mismatch",
                    "status": action.status,
                    "action": action,
                }

            if expected_fingerprint and action.action_fingerprint != expected_fingerprint:
                return {
                    "ok": False,
                    "reason": "fingerprint_mismatch",
                    "status": action.status,
                    "action": action,
                }

            now_iso = datetime.now(timezone.utc).isoformat()
            dec = decision.strip().lower()
            remembered = False

            if dec in ("approve", "approved", "allow", "yes"):
                self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? WHERE id = ? AND status = ?",
                    (STATUS_APPROVED, now_iso, action_id, STATUS_PENDING),
                )
                # HIGH tier actions must NEVER be auto-remembered
                if always and action.tier in (TIER_LOW, TIER_MEDIUM):
                    self.set_permission(
                        action.permission_key,
                        DECISION_ALWAYS_APPROVE,
                        approved=True,
                        notes=f"Remembered from approval {action_id}",
                    )
                    remembered = True
                self._conn.commit()
                updated = self.get_action(action_id)
                return {
                    "ok": True,
                    "decision": "approved",
                    "status": STATUS_APPROVED,
                    "remembered": remembered,
                    "action": updated,
                }

            if dec in ("deny", "denied", "reject", "no", "cancel"):
                self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? WHERE id = ? AND status = ?",
                    (STATUS_DENIED, now_iso, action_id, STATUS_PENDING),
                )
                if always:
                    self.set_permission(
                        action.permission_key,
                        DECISION_ALWAYS_DENY,
                        approved=False,
                        notes=f"Blocked from denial {action_id}",
                    )
                    remembered = True
                self._conn.commit()
                updated = self.get_action(action_id)
                return {
                    "ok": True,
                    "decision": "denied",
                    "status": STATUS_DENIED,
                    "remembered": remembered,
                    "action": updated,
                }

            return {"ok": False, "reason": "invalid_decision", "status": action.status}

    def consume_approved(
        self,
        action_id: str,
        *,
        expected_action_type: str,
        expected_fingerprint: str,
    ) -> Tuple[bool, str]:
        """Atomically consume a single-use approved token matching action + fingerprint."""
        with self._lock:
            self.expire_stale()
            action = self.get_action(action_id)
            if not action:
                return False, "Approval ID not found."
            if action.status == STATUS_EXPIRED:
                return False, "Approval token has expired."
            if action.status != STATUS_APPROVED:
                return False, f"Approval token cannot be used (status: {action.status})."
            if action.action_type != expected_action_type:
                return False, "Approval binding mismatch (action_type)."
            if action.action_fingerprint != expected_fingerprint:
                return False, "Approval binding mismatch (action_fingerprint)."

            now_iso = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                """
                UPDATE pending_actions
                SET status = ?, decision_at = COALESCE(decision_at, ?)
                WHERE id = ? AND status = ?
                """,
                (STATUS_EXECUTED, now_iso, action_id, STATUS_APPROVED),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return False, "Approval token already consumed."
            return True, "OK"

    def mark_executed(self, action_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE pending_actions SET status = ? WHERE id = ? AND status = ?",
                (STATUS_EXECUTED, action_id, STATUS_APPROVED),
            )
            self._conn.commit()

    def cancel_all_pending(self, reason: str = "emergency_stop") -> List[PendingApproval]:
        with self._lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            rows = self._conn.execute(
                """
                SELECT id, action_type, description, payload, permission_key,
                       action_fingerprint, tier, source, status, created_at,
                       expires_at, decision_at
                FROM pending_actions
                WHERE status IN (?, ?)
                """,
                (STATUS_PENDING, STATUS_APPROVED),
            ).fetchall()
            cancelled = [PendingApproval.from_row(r) for r in rows]
            self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? WHERE status IN (?, ?)",
                (STATUS_CANCELLED, now_iso, STATUS_PENDING, STATUS_APPROVED),
            )
            self._conn.commit()
            return cancelled

    def get_permission(self, permission_key: str) -> Optional[PermissionRule]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT permission_key, decision, times_approved, times_denied,
                       last_updated, notes
                FROM permission_memory WHERE permission_key = ?
                """,
                (permission_key,),
            ).fetchone()
            return PermissionRule.from_row(row) if row else None

    def set_permission(
        self,
        permission_key: str,
        decision: str,
        *,
        approved: bool = False,
        notes: str = "",
    ) -> None:
        with self._lock:
            now = datetime.now(timezone.utc).isoformat()
            existing = self.get_permission(permission_key)
            if existing:
                ta = existing.times_approved + (1 if approved else 0)
                td = existing.times_denied + (0 if approved else 1)
                self._conn.execute(
                    """
                    UPDATE permission_memory
                    SET decision = ?, times_approved = ?, times_denied = ?,
                        last_updated = ?, notes = ?
                    WHERE permission_key = ?
                    """,
                    (decision, ta, td, now, notes or existing.notes, permission_key),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO permission_memory
                    (permission_key, decision, times_approved, times_denied, last_updated, notes)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (permission_key, decision, 1 if approved else 0, 0 if approved else 1, now, notes),
                )
            self._conn.commit()

    def clear_permission(self, permission_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM permission_memory WHERE permission_key = ?", (permission_key,)
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                if getattr(self, "_conn", None) is not None:
                    self._conn.close()
                    self._conn = None
            except Exception:
                pass


import atexit as _atexit

approval_store = ApprovalStore()
_atexit.register(approval_store.close)

__all__ = [
    "ApprovalStore",
    "PendingApproval",
    "PermissionRule",
    "approval_store",
    "compute_action_fingerprint",
    "DECISION_ALWAYS_APPROVE",
    "DECISION_ALWAYS_DENY",
    "DECISION_ASK",
    "STATUS_PENDING",
    "STATUS_APPROVED",
    "STATUS_DENIED",
    "STATUS_EXPIRED",
    "STATUS_EXECUTED",
    "STATUS_CANCELLED",
    "TIER_TRIVIAL",
    "TIER_LOW",
    "TIER_MEDIUM",
    "TIER_HIGH",
]
