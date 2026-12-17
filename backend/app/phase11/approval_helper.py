"""Shared Phase 11 TIER_HIGH blocking approval helper backed by ApprovalStore."""

from __future__ import annotations

import time
from typing import Any, Dict

from ..config import settings
from ..security.approval_store import TIER_HIGH, approval_store
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.redaction import strip_credentials
from ..security.types import SecurityEventType


def request_phase11_approval(
    *,
    source: str,
    action_label: str,
    description: str,
    payload: Dict[str, Any],
    auto_wait: bool = True,
) -> Dict[str, Any]:
    """Create a pending TIER_HIGH approval in ApprovalStore and await decision or Emergency Stop."""
    if security_gateway.is_emergency_stopped():
        return {"approved": False, "blocked": True, "reason": "Emergency Stop is active."}

    pending = approval_store.queue_action(
        action_type=action_label,
        description=description,
        payload=payload,
        permission_key=action_label,
        tier=TIER_HIGH,
        source=source,
    )
    security_gateway._broadcast("approval_required", pending.to_dict())
    audit_logger.log_event(
        SecurityEventType.APPROVAL_REQUESTED,
        source=source,
        action=action_label,
        status="pending",
        content_preview=strip_credentials(description)[:220],
        action_taken=f"approval:{pending.id}",
    )
    if not auto_wait:
        return {"approved": False, "awaiting_approval": True, "approval": pending.to_dict()}

    timeout = float(min(getattr(settings, "APPROVAL_TTL_SECONDS", 180), 90))
    deadline = time.time() + timeout
    while time.time() < deadline:
        if security_gateway.is_emergency_stopped():
            return {"approved": False, "blocked": True, "reason": "Emergency Stop activated while awaiting approval."}
        approval_store.expire_stale()
        cur = approval_store.get_action(pending.id)
        if cur is None:
            return {"approved": False, "reason": "Approval expired or was dismissed."}
        if cur.status == "approved":
            return {"approved": True, "approval_id": pending.id}
        if cur.status in ("denied", "expired", "cancelled"):
            return {"approved": False, "reason": f"User {cur.status} action '{action_label}'."}
        time.sleep(0.25)
    return {"approved": False, "reason": f"Approval timed out for '{action_label}'."}
