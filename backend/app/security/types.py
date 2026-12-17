"""
JARVIS Security Data Types — Threat levels, scan findings, risk tiers, and gateway decisions.

Adapted in pure Python from OpenJarvis (https://github.com/open-jarvis/openjarvis),
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class ThreatLevel(str, Enum):
    """Severity classification for security findings."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RedactionMode(str, Enum):
    """Action mode when findings are detected."""

    WARN = "warn"
    REDACT = "redact"
    BLOCK = "block"


class RiskTier(str, Enum):
    """Execution confirmation tier for actions and tools."""

    TRIVIAL = "trivial"  # Safe fast-path execution without modal confirmation
    LOW = "low"          # Ask once, then optionally remember
    MEDIUM = "medium"    # Ask unless explicitly remembered for matching fingerprint
    HIGH = "high"        # Always ask, never auto-remember


class SecurityEventType(str, Enum):
    """Categories of recorded security audit events."""

    SECRET_DETECTED = "secret_detected"
    PII_DETECTED = "pii_detected"
    SENSITIVE_FILE_BLOCKED = "sensitive_file_blocked"
    PATH_TRAVERSAL_BLOCKED = "path_traversal_blocked"
    SSRF_BLOCKED = "ssrf_blocked"
    INJECTION_DETECTED = "injection_detected"
    TOOL_BLOCKED = "tool_blocked"
    TOOL_EXECUTED = "tool_executed"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_GRANTED = "approval_granted"
    APPROVAL_DENIED = "approval_denied"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_CANCELLED = "approval_cancelled"
    APPROVAL_REPLAY_BLOCKED = "approval_replay_blocked"
    EMERGENCY_STOP = "emergency_stop"
    EMERGENCY_RESET = "emergency_reset"
    GATEWAY_ERROR = "gateway_error"


@dataclass(slots=True)
class ScanFinding:
    """A single finding from a security scanner."""

    pattern_name: str
    matched_text: str
    threat_level: ThreatLevel
    start: int
    end: int
    description: str = ""


@dataclass(slots=True)
class ScanResult:
    """Aggregated result from one or more scanners."""

    findings: List[ScanFinding] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """Return ``True`` if no findings were detected."""
        return len(self.findings) == 0

    @property
    def highest_threat(self) -> Optional[ThreatLevel]:
        """Return the highest threat level among findings, or ``None``."""
        if not self.findings:
            return None
        order = [
            ThreatLevel.LOW,
            ThreatLevel.MEDIUM,
            ThreatLevel.HIGH,
            ThreatLevel.CRITICAL,
        ]
        return max(self.findings, key=lambda f: order.index(f.threat_level)).threat_level


@dataclass(slots=True)
class SecurityEvent:
    """A recorded security event for Merkle-chained audit logging."""

    event_type: SecurityEventType
    timestamp: float
    source: str = "system"
    actor: str = "jarvis"
    action: str = ""
    status: str = ""
    findings: List[ScanFinding] = field(default_factory=list)
    content_preview: str = ""
    action_taken: str = ""
    metadata_json: str = "{}"


@dataclass(slots=True)
class GatewayDecision:
    """Unified fail-closed security evaluation result."""

    allowed: bool
    blocked: bool
    requires_approval: bool
    reason: str
    tier: str = RiskTier.TRIVIAL.value
    risk_level: str = "low"
    approval_id: Optional[str] = None
    permission_key: str = ""
    action_fingerprint: str = ""
    description: str = ""
    expires_at: str = ""

    def to_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "blocked": self.blocked,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "tier": self.tier,
            "risk_level": self.risk_level,
            "approval_id": self.approval_id,
            "permission_key": self.permission_key,
            "action_fingerprint": self.action_fingerprint,
            "description": self.description,
            "expires_at": self.expires_at,
        }


__all__ = [
    "ThreatLevel",
    "RedactionMode",
    "RiskTier",
    "SecurityEventType",
    "ScanFinding",
    "ScanResult",
    "SecurityEvent",
    "GatewayDecision",
]
