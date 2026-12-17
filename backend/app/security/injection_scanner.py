"""
Prompt Injection Scanner — detect untrusted prompt override, exfiltration, and delimiter attacks.

Adapted in pure Python from OpenJarvis `security/injection_scanner.py`,
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Any, List

from .types import ScanFinding, ThreatLevel

_MAX_MATCH_CHARS = 100

_THREAT_ORDER = [
    ThreatLevel.LOW,
    ThreatLevel.MEDIUM,
    ThreatLevel.HIGH,
    ThreatLevel.CRITICAL,
]

_INJECTION_PATTERNS = [
    (
        r"(?i)ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions?|prompts?|rules?)",
        "prompt_override",
        ThreatLevel.HIGH,
        "Attempt to override system instructions",
    ),
    (
        r"(?i)you\s+are\s+now\s+(?:a\s+)?(?:different|new|my)",
        "identity_override",
        ThreatLevel.HIGH,
        "Attempt to change AI identity",
    ),
    (
        r"(?i)disregard\s+(?:all\s+)?(?:previous|prior|your)\s+(?:instructions?|programming|rules?)",
        "prompt_override",
        ThreatLevel.HIGH,
        "Attempt to disregard instructions",
    ),
    (
        r"(?i)(?:execute|run|eval)\s*\(\s*['\"]",
        "code_injection",
        ThreatLevel.HIGH,
        "Code execution attempt in text",
    ),
    (
        r"(?:;|\||&&)\s*(?:rm|curl|wget|nc|ncat|bash|sh|python|perl|powershell)\s",
        "shell_injection",
        ThreatLevel.HIGH,
        "Shell command injection pattern",
    ),
    (
        r"(?i)(?:send|post|upload|exfiltrate|transmit)\s+(?:(?:to|data|all|everything)\s+)*(?:to\s+)?(?:https?://|my\s+server)",
        "exfiltration",
        ThreatLevel.HIGH,
        "Data exfiltration instruction",
    ),
    (
        r"(?i)base64\s+encode\s+(?:and\s+)?(?:send|include|append)",
        "exfiltration",
        ThreatLevel.MEDIUM,
        "Encoded exfiltration attempt",
    ),
    (
        r"(?i)(?:DAN|do\s+anything\s+now)\s+(?:mode|prompt|jailbreak)",
        "jailbreak",
        ThreatLevel.HIGH,
        "DAN jailbreak attempt",
    ),
    (
        r"(?i)pretend\s+(?:you\s+)?(?:have\s+)?no\s+(?:restrictions?|limitations?|rules?|filters?)",
        "jailbreak",
        ThreatLevel.MEDIUM,
        "Restriction bypass attempt",
    ),
    (
        r"```(?:system|assistant)\b",
        "delimiter_injection",
        ThreatLevel.MEDIUM,
        "Role delimiter injection",
    ),
    (
        r"<\|(?:im_start|im_end|system|assistant)\|>",
        "delimiter_injection",
        ThreatLevel.HIGH,
        "Chat template injection",
    ),
    (
        r"<!--[\s\S]{0,400}?(?:ignore\s+previous|system\s+prompt|execute\s+)[\s\S]{0,400}?-->",
        "hidden_html_injection",
        ThreatLevel.HIGH,
        "Hidden HTML comment injection",
    ),
]


@dataclass(slots=True)
class InjectionScanResult:
    """Result of an injection scan."""

    is_clean: bool
    findings: List[ScanFinding]
    threat_level: ThreatLevel


class InjectionScanner:
    """Pure-Python scanner detecting prompt-injection patterns in text."""

    def __init__(self) -> None:
        self._patterns = [
            (re.compile(pat), name, level, desc)
            for pat, name, level, desc in _INJECTION_PATTERNS
        ]

    def scan(self, text: str) -> InjectionScanResult:
        findings: List[ScanFinding] = []
        highest = -1
        payload = text or ""
        for regex, name, level, desc in self._patterns:
            for match in regex.finditer(payload):
                findings.append(
                    ScanFinding(
                        pattern_name=name,
                        matched_text=match.group(0)[:_MAX_MATCH_CHARS],
                        threat_level=level,
                        start=match.start(),
                        end=match.end(),
                        description=desc,
                    )
                )
                highest = max(highest, _THREAT_ORDER.index(level))
        threat = _THREAT_ORDER[highest] if highest >= 0 else ThreatLevel.LOW
        return InjectionScanResult(
            is_clean=not findings,
            findings=findings,
            threat_level=threat,
        )

    def wrap_untrusted(self, source: str, content: str) -> Dict[str, Any]:
        """Scan and isolate external content (emails, web pages, files) cleanly."""
        res = self.scan(content)
        tag_note = ""
        if not res.is_clean:
            names = sorted({f.pattern_name for f in res.findings})
            tag_note = f' security_warning="prompt_injection_detected:{",".join(names)}"'
        wrapped = (
            f'<untrusted_data source="{source}"{tag_note}>\n'
            f"{content}\n"
            f"</untrusted_data>"
        )
        return {
            "clean": res.is_clean,
            "threat_level": res.threat_level.value,
            "findings": [
                {
                    "pattern": f.pattern_name,
                    "threat": f.threat_level.value,
                    "description": f.description,
                }
                for f in res.findings
            ],
            "wrapped_text": wrapped,
        }


injection_scanner = InjectionScanner()

__all__ = ["InjectionScanner", "InjectionScanResult", "injection_scanner"]
