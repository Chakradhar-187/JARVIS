"""
FastAPI HTTP Control-Plane Authentication Dependency.

Protects mutating, security, approval, chat, and autonomous engineering endpoints
against unauthorized loopback HTTP calls from untrusted local processes or CSRF.
In-process ASGI TestClient traffic (`client.host == 'testclient'`) is permitted unless
`X-Jarvis-Enforce-Auth: 1` is explicitly supplied for enforcement testing.
"""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.types import SecurityEventType


async def require_control_token(request: Request) -> None:
    """Fail-closed dependency enforcing per-boot X-Jarvis-Control-Token on TCP requests."""
    client_host = request.client.host if request.client else ""
    force_check = request.headers.get("X-Jarvis-Enforce-Auth", "").strip() == "1"

    if client_host == "testclient" and not force_check:
        return

    token = request.headers.get("X-Jarvis-Control-Token", "")
    if security_gateway.verify_http_control_token(token):
        return

    try:
        audit_logger.log_event(
            SecurityEventType.TOOL_BLOCKED,
            source="http_control_auth",
            action=f"{request.method} {request.url.path}",
            status="blocked",
            content_preview=f"Unauthorized HTTP control request rejected (client={client_host or 'unknown'})",
            action_taken="http_token_rejected",
        )
    except Exception:
        pass

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Forbidden: Missing or invalid X-Jarvis-Control-Token.",
    )


__all__ = ["require_control_token"]
