"""
JARVIS Phase 5 Security Package (pure Python, adapted from OpenJarvis Apache-2.0).
"""

from .approval_store import ApprovalStore, PendingApproval, approval_store, compute_action_fingerprint
from .audit import AuditLogger, audit_logger
from .file_policy import (
    filter_sensitive_paths,
    get_allowed_roots,
    has_ntfs_ads,
    is_sensitive_file,
    is_symlink_or_junction,
    validate_workspace_path,
)
from .gateway import SecurityGateway, security_gateway
from .injection_scanner import InjectionScanner, InjectionScanResult, injection_scanner
from .redaction import CredentialStripper, safe_error_message, sanitize_for_audit, strip_credentials
from .ssrf import check_ssrf, is_private_ip
from .types import (
    GatewayDecision,
    RedactionMode,
    RiskTier,
    ScanFinding,
    ScanResult,
    SecurityEvent,
    SecurityEventType,
    ThreatLevel,
)

__all__ = [
    "ApprovalStore",
    "PendingApproval",
    "approval_store",
    "compute_action_fingerprint",
    "AuditLogger",
    "audit_logger",
    "filter_sensitive_paths",
    "get_allowed_roots",
    "has_ntfs_ads",
    "is_sensitive_file",
    "is_symlink_or_junction",
    "validate_workspace_path",
    "SecurityGateway",
    "security_gateway",
    "InjectionScanner",
    "InjectionScanResult",
    "injection_scanner",
    "CredentialStripper",
    "safe_error_message",
    "sanitize_for_audit",
    "strip_credentials",
    "check_ssrf",
    "is_private_ip",
    "GatewayDecision",
    "RedactionMode",
    "RiskTier",
    "ScanFinding",
    "ScanResult",
    "SecurityEvent",
    "SecurityEventType",
    "ThreatLevel",
]
