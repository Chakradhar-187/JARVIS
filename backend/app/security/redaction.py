"""
Credential & Secret Redaction — ensures audit logs and outputs never leak secrets.

Adapted in pure Python from OpenJarvis `security/credential_stripper.py`,
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

import re
from typing import Any, List, Tuple

_CREDENTIAL_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z\-_]{30,}")),
    ("groq_api_key", re.compile(r"gsk_[0-9A-Za-z]{20,}")),
    ("nvidia_api_key", re.compile(r"nvapi-[0-9A-Za-z\-_]{20,}")),
    ("openrouter_api_key", re.compile(r"sk-or-v1-[0-9A-Za-z]{20,}")),
    ("telegram_bot_token", re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b")),
    ("oauth_access_token", re.compile(r"ya29\.[0-9A-Za-z\-_.]{20,}")),
    ("oauth_refresh_token", re.compile(r"1//[0-9A-Za-z\-_]{20,}")),
    ("google_client_secret", re.compile(r"GOCSPX-[0-9A-Za-z\-_]{16,}")),
    ("api_key", re.compile(r"sk-[a-zA-Z0-9_-]{20,}")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_token", re.compile(r"gh[pou]_[a-zA-Z0-9]{36}")),
    ("slack_token", re.compile(r"xox[baprs]-[0-9A-Za-z\-]+")),
    ("bearer_token", re.compile(r"Bearer\s+[a-zA-Z0-9_\-.=]{16,}", re.IGNORECASE)),
    (
        "env_secret",
        re.compile(
            r"(?i)\b(GEMINI_API_KEY|GROQ_API_KEY|NVIDIA_API_KEY|NIM_API_KEY|OPENROUTER_API_KEY|TELEGRAM_BOT_TOKEN|FISH_API_KEY|API_KEY|SECRET_KEY|"
            r"CLIENT_SECRET|REFRESH_TOKEN|ACCESS_TOKEN|PASSWORD)\b\s*[:=]\s*['\"]?([^\s'\",;]{6,})['\"]?"
        ),
    ),
]

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "gemini_api_key",
        "groq_api_key",
        "nvidia_api_key",
        "nim_api_key",
        "openrouter_api_key",
        "telegram_bot_token",
        "bot_token",
        "fish_api_key",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "password",
        "passwd",
        "pwd",
        "authorization",
        "auth_header",
        "credential",
        "credentials",
        "private_key",
    }
)


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    alt = False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


_PII_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("private_key_block", re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
    ("db_uri_secret", re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^:\s]+:([^@\s]{3,})@")),
    ("us_ssn", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("in_pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("in_aadhaar", re.compile(r"(?i)\b(?:aadhaar|aadhar|uid)\s*[:#\-]?\s*\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")),
    ("credit_card", re.compile(r"\b(?:\d[ \-]?){13,19}\b")),
]


class CredentialStripper:
    """Redacts credentials and secrets from arbitrary strings."""

    def __init__(self) -> None:
        self._patterns = _CREDENTIAL_PATTERNS

    def strip(self, text: str) -> str:
        if not text:
            return ""
        out = str(text)
        for label, pattern in self._patterns:
            if label == "env_secret":
                out = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED:{label}]", out)
            else:
                out = pattern.sub(f"[REDACTED:{label}]", out)
        return out


_stripper = CredentialStripper()


def strip_credentials(text: str) -> str:
    """Redact credentials from a string."""
    return _stripper.strip(text)


def strip_pii(text: str) -> Tuple[str, List[str]]:
    """Redact high-confidence PII / private keys / payment numbers before cloud transmission."""
    if not text:
        return "", []
    out = str(text)
    categories: List[str] = []

    for label, pattern in _PII_PATTERNS:
        if label == "credit_card":
            def _cc_sub(m: re.Match[str]) -> str:
                digits = re.sub(r"\D", "", m.group(0))
                if _luhn_valid(digits):
                    if "credit_card" not in categories:
                        categories.append("credit_card")
                    return "[REDACTED:credit_card]"
                return m.group(0)

            out = pattern.sub(_cc_sub, out)
        elif label == "db_uri_secret":
            if pattern.search(out):
                if label not in categories:
                    categories.append(label)
                out = pattern.sub(lambda m: m.group(0).replace(f":{m.group(1)}@", ":[REDACTED:db_password]@"), out)
        else:
            if pattern.search(out):
                if label not in categories:
                    categories.append(label)
                out = pattern.sub(f"[REDACTED:{label}]", out)

    return out, categories


def redact_for_cloud(text: str, *, mode: str = "document") -> Tuple[str, List[str]]:
    """Apply both credential stripping and PII redaction before data leaves for cloud models."""
    if not text:
        return "", []
    raw = str(text)
    cats: List[str] = []
    step1 = strip_credentials(raw)
    if step1 != raw:
        cats.append("credentials")
    step2, pii_cats = strip_pii(step1)
    for c in pii_cats:
        if c not in cats:
            cats.append(c)
    if cats:
        try:
            from .audit import audit_logger
            from .types import SecurityEventType, ThreatLevel

            audit_logger.log_event(
                SecurityEventType.PII_DETECTED,
                source=f"cloud_redaction:{mode}",
                action="redact_for_cloud",
                status="redacted",
                content_preview=f"Redacted categories={cats}",
                action_taken="cloud_payload_redacted",
                metadata={"mode": mode, "categories": cats, "threat_level": ThreatLevel.MEDIUM.value},
            )
        except Exception:
            pass
    return step2, cats


def sanitize_window_title(title: str) -> str:
    """Redact credentials, PII, and prompt-injection delimiters from OS window titles."""
    cleaned, _ = redact_for_cloud(title or "", mode="window_title")
    return cleaned.replace("<", "[").replace(">", "]")


def sanitize_for_audit(value: Any, *, max_depth: int = 5, max_str_len: int = 400) -> Any:
    """Recursively sanitize dicts/lists/strings before persisting to SQLite audit logs."""
    if max_depth <= 0:
        return "[TRUNCATED]"

    if isinstance(value, dict):
        sanitized = {}
        for k, v in value.items():
            key_s = str(k)
            if key_s.lower() in _SENSITIVE_FIELD_NAMES or any(
                s in key_s.lower() for s in ("secret", "password", "api_key", "token", "credential")
            ):
                sanitized[key_s] = "[REDACTED:secret_field]"
            else:
                sanitized[key_s] = sanitize_for_audit(
                    v, max_depth=max_depth - 1, max_str_len=max_str_len
                )
        return sanitized

    if isinstance(value, (list, tuple)):
        return [
            sanitize_for_audit(item, max_depth=max_depth - 1, max_str_len=max_str_len)
            for item in value[:50]
        ]

    if isinstance(value, bytes):
        return f"<bytes len={len(value)}>"

    if isinstance(value, str):
        cleaned = strip_credentials(value)
        if len(cleaned) > max_str_len:
            return cleaned[:max_str_len] + "...[truncated]"
        return cleaned

    return value


def safe_error_message(exc: Exception) -> str:
    """Return a credential-stripped exception summary."""
    return strip_credentials(f"{type(exc).__name__}: {exc}")


__all__ = [
    "CredentialStripper",
    "strip_credentials",
    "strip_pii",
    "redact_for_cloud",
    "sanitize_window_title",
    "sanitize_for_audit",
    "safe_error_message",
]
