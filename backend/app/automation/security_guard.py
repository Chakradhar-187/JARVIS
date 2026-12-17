"""
JARVIS Security Guard & Safety Enforcement Service
Guarantees user control over desktop automation:
- Enforces an explicit allowlist of automation actions.
- Intercepts high-risk operations (sending messages, payments, file deletions, software installations).
- Implements an instant Emergency Stop mechanism.
- Strictly blocks arbitrary shell commands, credential extractions, and UAC bypasses.
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass
import re

ALLOWLISTED_ACTIONS = {
    "launch_app",
    "focus_window",
    "minimize_window",
    "maximize_window",
    "restore_window",
    "resize_window",
    "close_window",
    "mouse_move",
    "mouse_click",
    "mouse_scroll",
    "type_text",
    "press_key",
    "hotkey",
    "screenshot",
    "read_clipboard",
    "write_clipboard",
    "inspect_ui",
    "ui_click",
    "ui_type",
    "browser_open",
    "browser_navigate",
    "browser_search",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_read",
    "browser_screenshot",
}

HIGH_RISK_PATTERNS = [
    r"\b(delete|remove|rmdir|unlink|erase)\b",
    r"\b(pay|payment|purchase|checkout|buy|order|charge)\b",
    r"\b(send\s+(email|message|dm|tweet)|post|tweet|publish)\b",
    r"\b(overwrite|format|wipe)\b",
    r"\b(install|uninstall|setup\.exe)\b",
    r"\b(regedit|bypasuac|elevate|admin)\b",
    r"\b(upload\s+(private|key|secret|password|credential))\b",
]

@dataclass
class SecurityCheckResult:
    allowed: bool
    requires_confirmation: bool
    blocked: bool
    reason: str
    confirmation_prompt: Optional[str] = None
    action_type: str = ""
    params: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_confirmation": self.requires_confirmation,
            "blocked": self.blocked,
            "reason": self.reason,
            "confirmation_prompt": self.confirmation_prompt,
            "action_type": self.action_type,
            "params": self.params,
        }

from ..security.gateway import security_gateway


class SecurityGuard:
    def __init__(self):
        self._pending_confirmations: Dict[str, Dict[str, Any]] = {}

    @property
    def _emergency_stopped(self) -> bool:
        return security_gateway.is_emergency_stopped()

    @_emergency_stopped.setter
    def _emergency_stopped(self, value: bool) -> None:
        if value:
            security_gateway.emergency_stop(source="security_guard")
        else:
            security_gateway.reset_emergency_stop(source="security_guard")

    def is_emergency_stopped(self) -> bool:
        return security_gateway.is_emergency_stopped()

    def emergency_stop(self) -> Dict[str, Any]:
        self._pending_confirmations.clear()
        return security_gateway.emergency_stop(source="security_guard")

    def reset_emergency_stop(self):
        security_gateway.reset_emergency_stop(source="security_guard")

    def check_action(self, action_type: str, params: Dict[str, Any]) -> SecurityCheckResult:
        param_dict = params if isinstance(params, dict) else {"text": str(params)}
        # Preserve SecurityGuard API contract while enforcing unified fail-closed gateway
        decision = security_gateway.check_action(action_type, param_dict, source="security_guard")

        if decision.blocked:
            return SecurityCheckResult(
                allowed=False,
                requires_confirmation=False,
                blocked=True,
                reason=decision.reason,
                action_type=action_type,
                params=param_dict,
            )

        # Also honor legacy HIGH_RISK_PATTERNS even for trivial desktop ops (e.g. type_text with payment)
        text_content = (
            str(param_dict.get("text", ""))
            + " "
            + str(param_dict.get("url", ""))
            + " "
            + str(param_dict.get("target", ""))
        )
        if decision.requires_approval:
            prompt = decision.description or (
                f"Action '{action_type}' requires explicit approval: {decision.reason}"
            )
            return SecurityCheckResult(
                allowed=False,
                requires_confirmation=True,
                blocked=False,
                reason=decision.reason,
                confirmation_prompt=prompt,
                action_type=action_type,
                params=param_dict,
            )

        for pattern in HIGH_RISK_PATTERNS:
            if re.search(pattern, text_content, re.IGNORECASE):
                prompt = (
                    f"Action '{action_type}' entails high-risk activity matching rule '{pattern}'. "
                    f"Do you confirm execution of this action, sir?"
                )
                return SecurityCheckResult(
                    allowed=False,
                    requires_confirmation=True,
                    blocked=False,
                    reason="High-risk action requires explicit user confirmation.",
                    confirmation_prompt=prompt,
                    action_type=action_type,
                    params=param_dict,
                )

        return SecurityCheckResult(
            allowed=True,
            requires_confirmation=False,
            blocked=False,
            reason=decision.reason or "Action permitted under standard automation policy.",
            action_type=action_type,
            params=param_dict,
        )


security_guard = SecurityGuard()
