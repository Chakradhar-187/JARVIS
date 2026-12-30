"""
Unified Security Gateway — Fail-Closed Control Plane across ALL JARVIS execution routes.

Single enforcement authority coordinating:
  - Emergency Stop state & active-session/stream cancellation
  - Comprehensive allowlist & high-risk pattern detection
  - Windows NTFS-safe file sensitivity & workspace containment
  - SSRF URL validation
  - Prompt injection detection on untrusted text
  - Tiered action-bound ApprovalStore (with WebSocket HUD sync + verbal fallback)
  - Hash-chained, credential-free AuditLogger
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple

from ..config import settings

from .approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXPIRED,
    TIER_HIGH,
    TIER_LOW,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
    PendingApproval,
    approval_store,
    compute_action_fingerprint,
)
from .audit import AuditLogger, audit_logger
from .file_policy import (
    has_ntfs_ads,
    is_sensitive_file,
    validate_dev_workspace_path,
    validate_workspace_path,
)
from .injection_scanner import injection_scanner
from .redaction import sanitize_for_audit, strip_credentials
from .ssrf import check_ssrf
from .types import GatewayDecision, SecurityEventType

logger = logging.getLogger("jarvis.security.gateway")

# Exhaustive set of legitimate JARVIS actions across Phase 1-5
GATEWAY_ALLOWLISTED_ACTIONS: Set[str] = {
    # Legacy workflow_engine / REST desktop actions (must preserve compatibility)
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
    "ui_automation",
    "browser_open",
    "browser_navigate",
    "browser_new_tab",
    "browser_search",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_read",
    "browser_screenshot",
    "browser_close",
    # Voice / intent / LLM tool actions
    "emergency_stop",
    "reset_emergency_stop",
    "identity_switch",
    "connectivity_override",
    "orb_control",
    "voiceid_manage",
    "provider_key_manage",
    "telegram_manage",
    "open_whatsapp",
    "close_whatsapp",
    "whatsapp_open_chat",
    "whatsapp_switch_chat",
    "whatsapp_prepare_message",
    "whatsapp_send",
    "whatsapp_clear_draft",
    "whatsapp_check_unread",
    "whatsapp_read_unread",
    "whatsapp_call",
    "whatsapp_video_call",
    "open_chrome",
    "chrome_select_profile",
    "play_music",
    "youtube_control",
    "youtube_skip_ad",
    "calculator_compute",
    "calculator_clear",
    "math_evaluate",
    "brightness_control",
    "volume_control",
    "system_lock",
    "in_app_search",
    "app_control",
    "notepad_open",
    "notepad_write",
    "notepad_newline",
    "notepad_delete",
    "notepad_clear",
    "notepad_save",
    "image_generate",
    "camera_capture",
    "screen_vision",
    "weather",
    "current_time",
    "gmail_list",
    "gmail_read",
    "gmail_open",
    "file_find",
    "file_open",
    "file_read",
    "file_summarize",
    "memory_remember",
    "memory_recall",
    "memory_forget",
    "memory_summary",
    "reminder_create",
    "reminder_list",
    "reminder_delete",
    "task_create",
    "task_list",
    "task_complete",
    "task_delete",
    "note_create",
    "note_list",
    "note_search",
    "note_delete",
    "daily_summary",
    # Phase 6 Autonomous Software Engineering Engine
    "dev_plan",
    "dev_list_dir",
    "dev_create_dir",
    "dev_read_file",
    "dev_write_file",
    "dev_edit_file",
    "dev_apply_patch",
    "dev_delete_file",
    "dev_sqlite_query",
    "dev_git_inspect",
    "dev_git_mutating",
    "dev_install_deps",
    "dev_run_command",
    "dev_start_server",
    "dev_stop_server",
    "dev_check_server",
    "dev_open_preview",
    # Phase 7 MCP Protocol & Dynamic Skills
    "mcp_connect_server",
    "mcp_disconnect_server",
    "mcp_call_tool",
    "skill_import",
    "skill_execute",
    "skill_toggle",
    # Phase 9 Persistent Agents, Deep Research & Proactive Intelligence
    "schedule_job",
    "schedule_manage",
    "research_run",
    "research_pdf",
    "website_monitor",
    "proactive_toggle",
    "proactive_briefing",
    "agent_delegate",
    # Phase 11 Autonomous Browser Agent, Windows Computer Control & Offline AI
    "autonomous_browser_run",
    "autonomous_desktop_run",
    "local_llm_inference",
    "offline_file_analyze",
    "browser_consequential_click",
    "browser_form_submit",
    "browser_upload_file",
    "computer_sensitive_action",
    # Phase 12 Universal Semantic Routing & Document Intelligence
    "document_query",
    "document_summarize",
    "document_compare",
    "document_extract_requirements",
    "multi_tool_execute",
    # Phase 14 Intelligent Windows Automation (Freefall Hybrid)
    "windows_agent_execute",
    "uia_inspect",
    "uia_action",
    "change_gate_check",
    # Phase 15 Freefall Execution Modes
    "execution_mode_set",
    "guide_observe",
    "preview_plan",
}

EXECUTABLE_EXTENSIONS: Set[str] = {
    ".exe",
    ".bat",
    ".cmd",
    ".ps1",
    ".vbs",
    ".msi",
    ".reg",
    ".scr",
    ".com",
    ".hta",
    ".wsf",
}

BLOCKED_DANGEROUS_PATTERNS = [
    r"(?i)\brm\s+-rf\b",
    r"(?i)\bdel\s+/[fqs]\b",
    r"(?i)\bformat\s+[a-z]:",
    r"(?i)\brmdir\s+/s\b",
    r"(?i)\bshutdown\b",
    r"(?i)\brestart-computer\b",
    r"(?i)\bstop-computer\b",
    r"(?i)\breg\s+delete\b",
    r"(?i)\bpowershell\b.*\s-(?:e|enc|encodedcommand)\b",
    r"(?i)\bcmd(?:\.exe)?\s+/c\b.*\b(?:del|rmdir|format|reg|powershell)\b",
]

HIGH_RISK_PATTERNS = [
    r"(?i)\bdelete\s+file\b",
    r"(?i)\bremove\s+directory\b",
    r"(?i)\buninstall\b",
    r"(?i)\bpayment\b",
    r"(?i)\btransfer\s+money\b",
    r"(?i)\bpurchase\b",
    r"(?i)\bcheckout\b",
    r"(?i)\bsend\s+email\b",
    r"(?i)\bdrop\s+table\b",
]

# Risk tier defaults by canonical action type
ACTION_TIERS: Dict[str, str] = {
    # High-risk external/irreversible actions: always ask, never auto-remember
    "whatsapp_call": TIER_HIGH,
    "whatsapp_video_call": TIER_HIGH,
    "file_open_executable": TIER_HIGH,
    # Medium-risk mutating / outbound actions: explicit approval unless remembered
    "whatsapp_send": TIER_MEDIUM,
    "notepad_clear": TIER_MEDIUM,
    "notepad_delete": TIER_MEDIUM,
    "notepad_save": TIER_MEDIUM,
    "memory_forget": TIER_MEDIUM,
    "reminder_delete": TIER_MEDIUM,
    "task_delete": TIER_MEDIUM,
    "note_delete": TIER_MEDIUM,
    "force_close_window": TIER_MEDIUM,
    # Phase 6 Autonomous Engineering risk tiers
    "dev_install_deps": TIER_HIGH,
    "dev_delete_file": TIER_HIGH,
    "dev_git_mutating": TIER_HIGH,
    # Phase 11 Browser & Computer Control high-risk consequential gates
    "browser_consequential_click": TIER_HIGH,
    "browser_form_submit": TIER_HIGH,
    "browser_upload_file": TIER_HIGH,
    "computer_sensitive_action": TIER_HIGH,
}


class SecurityGateway:
    """Centralized, fail-closed policy enforcement engine for JARVIS Phase 5."""

    def __init__(
        self,
        store: Optional[ApprovalStore] = None,
        audit: Optional[AuditLogger] = None,
    ) -> None:
        self._store = store or approval_store
        self._audit = audit or audit_logger
        self._lock = threading.RLock()
        self._emergency_stopped: bool = False
        self._executors: Dict[str, Tuple[str, Callable[[], Any]]] = {}
        self._ws_broadcaster: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        self._ws_loop: Optional[asyncio.AbstractEventLoop] = None
        self._cancel_hooks: Dict[str, Callable[[], Any]] = {}
        self._stop_epoch: int = 0
        self._http_control_token: str = secrets.token_urlsafe(32)

    @property
    def http_control_token(self) -> str:
        """Per-boot cryptographic control token required for loopback REST control."""
        return self._http_control_token

    def verify_http_control_token(self, token: str) -> bool:
        """Constant-time validation of the HTTP control token."""
        if not token or not isinstance(token, str):
            return False
        return secrets.compare_digest(token.strip(), self._http_control_token)

    def is_authorized_ws_origin(self, origin: Optional[str]) -> bool:
        """Validate WebSocket Origin against configured UI origins (empty is rejected over TCP)."""
        raw = str(origin or "").strip().rstrip("/").lower()
        if not raw:
            return False
        allowed = {o.strip().rstrip("/").lower() for o in settings.CORS_ORIGINS if o.strip()}
        return raw in allowed

    # ------------------------------------------------------------------
    # Emergency Stop & Cancellation Coordination
    # ------------------------------------------------------------------

    @property
    def stop_epoch(self) -> int:
        with self._lock:
            return self._stop_epoch

    def is_emergency_stopped(self) -> bool:
        with self._lock:
            return self._emergency_stopped

    def register_ws_broadcaster(
        self,
        broadcaster: Callable[[Dict[str, Any]], Awaitable[None]],
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        with self._lock:
            self._ws_broadcaster = broadcaster
            self._ws_loop = loop

    def register_cancel_hook(self, name: str, fn: Callable[[], Any]) -> None:
        with self._lock:
            self._cancel_hooks[name] = fn

    def _broadcast(self, event_type: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            broadcaster = self._ws_broadcaster
            loop = self._ws_loop
        if not broadcaster:
            return
        message = {"type": event_type, "payload": payload}
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None

            if running_loop and running_loop.is_running():
                running_loop.create_task(broadcaster(message))
            elif loop and loop.is_running():
                asyncio.run_coroutine_threadsafe(broadcaster(message), loop)
        except Exception as exc:
            logger.debug(f"Security WS broadcast skipped: {exc}")

    def emergency_stop(self, *, source: str = "system") -> Dict[str, Any]:
        cancelled_approvals = []
        with self._lock:
            self._emergency_stopped = True
            self._stop_epoch += 1
            self._executors.clear()
            hooks = list(self._cancel_hooks.items())

        try:
            cancelled_approvals = self._store.cancel_all_pending(reason="emergency_stop")
        except Exception as exc:
            logger.error(f"Failed cancelling pending approvals during emergency stop: {exc}")

        for item in cancelled_approvals:
            self._safe_audit(
                SecurityEventType.APPROVAL_CANCELLED,
                source=source,
                action=item.action_type,
                status="cancelled",
                content_preview=f"approval_id={item.id}",
                action_taken="emergency_stop_cancelled",
            )
            self._broadcast(
                "approval_expired",
                {
                    "id": item.id,
                    "action_type": item.action_type,
                    "reason": "emergency_stop",
                    "status": "cancelled",
                },
            )

        cancelled_subsystems = []
        for hook_name, hook_fn in hooks:
            try:
                hook_fn()
                cancelled_subsystems.append(hook_name)
            except Exception as exc:
                logger.warning(f"Cancellation hook '{hook_name}' failed: {exc}")

        self._safe_audit(
            SecurityEventType.EMERGENCY_STOP,
            source=source,
            action="emergency_stop",
            status="active",
            content_preview="Emergency Stop engaged across all JARVIS subsystems",
            action_taken="halted_all_automations",
            metadata={"cancelled_approvals": len(cancelled_approvals), "hooks": cancelled_subsystems},
        )
        self._broadcast(
            "emergency_stop_state",
            {
                "active": True,
                "source": source,
                "cancelled_approvals": len(cancelled_approvals),
            },
        )
        return {
            "success": True,
            "active": True,
            "cancelled_approvals": len(cancelled_approvals),
            "message": "EMERGENCY STOP ACTIVATED. All desktop, browser, and tool automations have been halted immediately.",
        }

    def reset_emergency_stop(self, *, source: str = "system") -> Dict[str, Any]:
        with self._lock:
            self._emergency_stopped = False
        self._safe_audit(
            SecurityEventType.EMERGENCY_RESET,
            source=source,
            action="reset_emergency_stop",
            status="inactive",
            content_preview="Emergency Stop cleared",
            action_taken="reset",
        )
        self._broadcast("emergency_stop_state", {"active": False, "source": source})
        return {
            "success": True,
            "active": False,
            "message": "Emergency Stop reset. Autonomous actions re-enabled.",
        }

    # ------------------------------------------------------------------
    # Safe Fail-Closed Evaluation
    # ------------------------------------------------------------------

    def _safe_audit(self, event_type: SecurityEventType, **kwargs) -> None:
        try:
            self._audit.log_event(event_type, **kwargs)
        except Exception as exc:
            logger.error(f"Audit log failure: {exc}")

    def _extract_candidate_text(self, params: Dict[str, Any]) -> str:
        parts = []
        for key in ("text", "command", "query", "value", "content", "message", "directive"):
            if key in params and params[key] is not None:
                parts.append(str(params[key]))
        return " ".join(parts)

    def _determine_tier(self, action_type: str, params: Dict[str, Any]) -> str:
        if action_type == "file_open":
            p_str = str(params.get("path") or params.get("file_path") or "").strip().lower()
            suffix = Path(p_str).suffix.lower() if p_str else ""
            if suffix in EXECUTABLE_EXTENSIONS:
                return TIER_HIGH
            return TIER_TRIVIAL

        if action_type == "dev_git_inspect":
            subcmd = str(params.get("subcommand") or "status").strip().lower()
            if subcmd in ("init", "add", "commit"):
                return TIER_MEDIUM
            return TIER_TRIVIAL

        if action_type == "close_window" and params.get("force"):
            return TIER_MEDIUM

        if action_type == "mcp_connect_server":
            return TIER_HIGH
        if action_type == "mcp_disconnect_server":
            return TIER_TRIVIAL
        if action_type == "mcp_call_tool":
            if params.get("read_only") and not params.get("destructive"):
                return TIER_TRIVIAL
            return TIER_HIGH
        if action_type == "skill_import":
            if params.get("executable") or params.get("capabilities") or params.get("scripts_present"):
                return TIER_HIGH
            return TIER_MEDIUM
        if action_type == "skill_execute":
            if params.get("executable") or params.get("capabilities"):
                return TIER_HIGH
            return TIER_TRIVIAL
        if action_type == "skill_toggle":
            return TIER_TRIVIAL

        combined_text = self._extract_candidate_text(params)
        for pat in HIGH_RISK_PATTERNS:
            if re.search(pat, combined_text):
                return TIER_HIGH

        return ACTION_TIERS.get(action_type, TIER_TRIVIAL)

    def _permission_key_for(self, action_type: str, params: Dict[str, Any]) -> str:
        target = (
            params.get("contact")
            or params.get("path")
            or params.get("file_path")
            or params.get("key")
            or params.get("url")
            or params.get("app")
            or "default"
        )
        safe_target = strip_credentials(str(target)).strip().lower()[:64]
        return f"{action_type}:{safe_target}"

    def _describe_action(self, action_type: str, params: Dict[str, Any]) -> str:
        if action_type == "whatsapp_send":
            return f"Send WhatsApp message to {params.get('contact', 'current chat')}: \"{str(params.get('message', ''))[:80]}\""
        if action_type in ("whatsapp_call", "whatsapp_video_call"):
            kind = "video call" if action_type == "whatsapp_video_call" else "voice call"
            return f"Place WhatsApp {kind} to {params.get('contact', 'contact')}"
        if action_type == "notepad_clear":
            return "Clear all text in active Notepad document"
        if action_type == "notepad_delete":
            return f"Delete text/lines in Notepad ({params.get('spec') or params.get('start_line') or 'selected'})"
        if action_type == "notepad_save":
            return f"Save Notepad file ({params.get('filename') or 'dialog'})"
        if action_type == "file_open":
            return f"Execute/open file: {params.get('path') or params.get('file_path')}"
        if action_type == "memory_forget":
            return f"Delete memory matching '{params.get('key', '')}'"
        if action_type == "mcp_connect_server":
            return f"Connect external MCP server '{params.get('server', '')}' via {params.get('transport', 'stdio')}"
        if action_type == "mcp_call_tool":
            return f"Invoke MCP tool '{params.get('tool', '')}' on server '{params.get('server', '')}'"
        if action_type == "skill_import":
            return f"Import external skill '{params.get('name', '')}'"
        if action_type == "skill_execute":
            return f"Execute skill '{params.get('name', '')}'"
        return f"Execute {action_type}"

    def check_action(
        self,
        action_type: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        source: str = "system",
        bypass_approval_check: bool = False,
        approved_id: Optional[str] = None,
    ) -> GatewayDecision:
        """
        Evaluate whether an action is blocked, requires explicit approval, or allowed.
        FAILS CLOSED on any unexpected exception inside policy evaluation.
        """
        try:
            return self._check_action_inner(
                action_type,
                params or {},
                source=source,
                bypass_approval_check=bypass_approval_check,
                approved_id=approved_id,
            )
        except Exception as exc:
            err_msg = f"Security evaluation failed (fail-closed): {type(exc).__name__}"
            self._safe_audit(
                SecurityEventType.GATEWAY_ERROR,
                source=source,
                action=str(action_type),
                status="blocked",
                content_preview=strip_credentials(str(exc)),
                action_taken="fail_closed_block",
            )
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason=err_msg,
                tier=TIER_HIGH,
                risk_level="critical",
            )

    def _check_action_inner(
        self,
        action_type: str,
        params: Dict[str, Any],
        *,
        source: str,
        bypass_approval_check: bool,
        approved_id: Optional[str],
    ) -> GatewayDecision:
        act = str(action_type or "").strip().lower()
        if not act:
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason="Missing action type (fail-closed).",
                tier=TIER_HIGH,
                risk_level="high",
            )

        # 1. Emergency Stop always overrides EVERYTHING except reset/stop itself
        if self.is_emergency_stopped() and act not in ("reset_emergency_stop", "emergency_stop"):
            self._safe_audit(
                SecurityEventType.TOOL_BLOCKED,
                source=source,
                action=act,
                status="blocked",
                content_preview="Blocked by Emergency Stop",
                action_taken="emergency_stop_block",
                metadata={"params": params},
            )
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason="Blocked: Emergency Stop is currently active. Reset Emergency Stop to resume.",
                tier=TIER_HIGH,
                risk_level="high",
            )

        # 2. Strict allowlist enforcement (fail closed for unknown actions; keep arbitrary shell disabled)
        if act in ("shell_exec", "dev_shell_exec", "arbitrary_shell"):
            self._safe_audit(
                SecurityEventType.TOOL_BLOCKED,
                source=source,
                action=act,
                status="blocked",
                content_preview="Arbitrary shell execution blocked by Phase 6 Windows isolation policy",
                action_taken="arbitrary_shell_disabled",
            )
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason=(
                    "Blocked: Arbitrary shell execution is disabled on Windows because non-admin "
                    "AppContainer/RestrictedSID DLL loading blocks arbitrary user-installed runtimes; "
                    "only allowlisted isolated engineering runners are permitted."
                ),
                tier=TIER_HIGH,
                risk_level="critical",
            )

        if act not in GATEWAY_ALLOWLISTED_ACTIONS:
            self._safe_audit(
                SecurityEventType.TOOL_BLOCKED,
                source=source,
                action=act,
                status="blocked",
                content_preview=f"Unlisted action '{act}' blocked",
                action_taken="allowlist_block",
                metadata={"params": params},
            )
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason=f"Action '{act}' is not in the JARVIS allowlist.",
                tier=TIER_HIGH,
                risk_level="high",
            )

        # 2b. Security Gate: AppContainer + Pure-Python Git + Safe Binary Dependency Policy
        if act == "dev_git_inspect":
            subcmd = str(params.get("subcommand") or "status").strip().lower()
            if subcmd not in ("init", "status", "diff", "log", "add", "commit"):
                self._safe_audit(
                    SecurityEventType.TOOL_BLOCKED,
                    source=source,
                    action=act,
                    status="blocked",
                    content_preview=f"Blocked unsupported git subcommand '{subcmd}'",
                    action_taken="git_subcommand_block",
                )
                return GatewayDecision(
                    allowed=False,
                    blocked=True,
                    requires_approval=False,
                    reason=f"Blocked: git subcommand '{subcmd}' is not permitted in workspace Dulwich Git.",
                    tier=TIER_HIGH,
                    risk_level="high",
                )

        if act == "dev_install_deps":
            eco = str(params.get("ecosystem") or "npm").strip().lower()
            pkgs = [str(p).strip().lower() for p in (params.get("packages") or []) if str(p).strip()]
            if eco not in ("npm", "pip"):
                self._safe_audit(
                    SecurityEventType.TOOL_BLOCKED,
                    source=source,
                    action=act,
                    status="blocked",
                    content_preview=f"Blocked unknown ecosystem '{eco}'",
                    action_taken="runner_unisolatable_block",
                )
                return GatewayDecision(
                    allowed=False,
                    blocked=True,
                    requires_approval=False,
                    reason=f"Blocked: Unknown package ecosystem '{eco}' (allowed: npm, pip).",
                    tier=TIER_HIGH,
                    risk_level="high",
                )
            for p in pkgs:
                if eco == "pip" and any(p.startswith(pre) for pre in ("git+", "http://", "https://", "file://", "ssh://")):
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason=f"Blocked arbitrary URL/VCS pip target {p!r}; use binary PyPI wheels only.",
                        tier=TIER_HIGH,
                        risk_level="high",
                    )

        if act in ("dev_run_command", "dev_start_server"):
            runner = str(params.get("runner") or "").strip().lower()
            raw_args = [str(x).strip() for x in (params.get("args") or [])]
            allowed_runners = ("node", "npm", "npx", "python", "pytest") if act == "dev_run_command" else ("node", "python")
            if runner not in allowed_runners:
                self._safe_audit(
                    SecurityEventType.TOOL_BLOCKED,
                    source=source,
                    action=act,
                    status="blocked",
                    content_preview=f"Blocked disallowed runner '{runner}' on {act}",
                    action_taken="runner_unisolatable_block",
                )
                return GatewayDecision(
                    allowed=False,
                    blocked=True,
                    requires_approval=False,
                    reason=(
                        f"Blocked: Runner '{runner}' is not allowed on {act} (allowed: {allowed_runners})."
                    ),
                    tier=TIER_HIGH,
                    risk_level="high",
                )
            if runner == "npm":
                subcmd = raw_args[0].lower() if raw_args else ""
                if subcmd not in ("ls", "list", "view", "info", "run", "test", "start"):
                    self._safe_audit(
                        SecurityEventType.TOOL_BLOCKED,
                        source=source,
                        action=act,
                        status="blocked",
                        content_preview=f"Blocked npm subcommand '{subcmd}' via {act}",
                        action_taken="npm_script_block",
                    )
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason=(
                            f"Blocked: npm subcommand '{subcmd}' is disabled under dev_run_command "
                            "(only dev_install_deps installs packages with --ignore-scripts)."
                        ),
                        tier=TIER_HIGH,
                        risk_level="high",
                    )
                if subcmd == "run" and len(raw_args) >= 2:
                    s_name = raw_args[1].lower()
                    if s_name.split(":")[0] in (
                        "preinstall", "install", "postinstall", "preuninstall", "uninstall",
                        "postuninstall", "prepublish", "prepublishonly", "prepare", "prepack", "postpack",
                    ) or s_name in ("preinstall", "install", "postinstall", "prepare"):
                        return GatewayDecision(
                            allowed=False,
                            blocked=True,
                            requires_approval=False,
                            reason=f"Blocked: lifecycle hook script '{raw_args[1]}' cannot execute.",
                            tier=TIER_HIGH,
                            risk_level="high",
                        )
                for a in raw_args:
                    al = a.lower()
                    if any(b in al for b in ("ignore-scripts=false", "script-shell", "scripts-prepend-node-path", "--shell")):
                        return GatewayDecision(
                            allowed=False,
                            blocked=True,
                            requires_approval=False,
                            reason="Blocked: attempting to override --ignore-scripts policy.",
                            tier=TIER_HIGH,
                            risk_level="critical",
                        )
            elif runner == "npx":
                if any(a.lower() in ("-c", "--call") for a in raw_args):
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason="Blocked: shell execution flags inside npx are disabled.",
                        tier=TIER_HIGH,
                        risk_level="high",
                    )
            elif runner in ("python", "pytest"):
                if len(raw_args) >= 2 and raw_args[0] == "-m" and raw_args[1].lower() == "pip":
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason="Use dev_install_deps so pip installs receive explicit user approval.",
                        tier=TIER_HIGH,
                        risk_level="high",
                    )
                if runner == "python" and "-m" not in raw_args and any(a.lower() == "-c" or a.lower().startswith("-c") for a in raw_args):
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason="Blocked: inline `python -c` execution is disabled; write a workspace file.",
                        tier=TIER_HIGH,
                        risk_level="high",
                    )

        # 3. Dangerous / Destructive Shell Patterns
        combined_text = self._extract_candidate_text(params)
        for pat in BLOCKED_DANGEROUS_PATTERNS:
            if re.search(pat, combined_text):
                self._safe_audit(
                    SecurityEventType.TOOL_BLOCKED,
                    source=source,
                    action=act,
                    status="blocked",
                    content_preview="Dangerous shell or system destruction pattern blocked",
                    action_taken="dangerous_pattern_block",
                    metadata={"params": params},
                )
                return GatewayDecision(
                    allowed=False,
                    blocked=True,
                    requires_approval=False,
                    reason="Blocked: Action contains dangerous or destructive system command pattern.",
                    tier=TIER_HIGH,
                    risk_level="critical",
                )

        # 4. SSRF Protection on URLs
        from urllib.parse import urlparse as _urlparse
        for url_key in ("url", "target_url", "link"):
            raw_url = params.get(url_key)
            if raw_url and isinstance(raw_url, str):
                # Allow strictly local managed preview/health-check only for Phase 6 dev_open_preview/dev_check_server
                if act in ("dev_open_preview", "dev_check_server") or (act == "mcp_connect_server" and params.get("allow_loopback")):
                    pu = _urlparse(raw_url.strip())
                    if (pu.scheme or "").lower() == "http" and (pu.hostname or "").lower() in ("127.0.0.1", "localhost"):
                        continue
                ssrf_err = check_ssrf(raw_url)
                if ssrf_err:
                    self._safe_audit(
                        SecurityEventType.SSRF_BLOCKED,
                        source=source,
                        action=act,
                        status="blocked",
                        content_preview=ssrf_err,
                        action_taken="ssrf_block",
                        metadata={"url": raw_url},
                    )
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason=f"Blocked by SSRF policy: {ssrf_err}",
                        tier=TIER_HIGH,
                        risk_level="critical",
                    )

        # 5. Workspace Path & Sensitive File Protection
        path_keys = (
            ("path", "file_path", "filepath", "target_path", "cwd", "working_dir", "workspace", "project_root", "db_path")
            if act.startswith("dev_")
            else ("path", "file_path", "filepath", "target_path")
        )
        for path_key in path_keys:
            raw_path = params.get(path_key)
            if raw_path and isinstance(raw_path, str):
                if has_ntfs_ads(raw_path) or is_sensitive_file(raw_path):
                    self._safe_audit(
                        SecurityEventType.SENSITIVE_FILE_BLOCKED,
                        source=source,
                        action=act,
                        status="blocked",
                        content_preview=f"Blocked sensitive/ADS path on {act}",
                        action_taken="sensitive_file_block",
                        metadata={"path": raw_path},
                    )
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason="Blocked: Access to sensitive credential files or NTFS streams is prohibited.",
                        tier=TIER_HIGH,
                        risk_level="critical",
                    )
                if act.startswith("dev_"):
                    ok_path, path_reason, _ = validate_dev_workspace_path(
                        raw_path, project_root=params.get("project_root")
                    )
                else:
                    ok_path, path_reason, _ = validate_workspace_path(raw_path)
                if not ok_path:
                    self._safe_audit(
                        SecurityEventType.PATH_TRAVERSAL_BLOCKED,
                        source=source,
                        action=act,
                        status="blocked",
                        content_preview=path_reason,
                        action_taken="path_policy_block",
                        metadata={"path": raw_path},
                    )
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason=path_reason,
                        tier=TIER_HIGH,
                        risk_level="high",
                    )

        # 6. Injection scanning on untrusted payloads / memory writes
        if act in ("memory_remember", "note_create", "whatsapp_send"):
            scan_res = injection_scanner.scan(combined_text)
            if not scan_res.is_clean:
                self._safe_audit(
                    SecurityEventType.INJECTION_DETECTED,
                    source=source,
                    action=act,
                    status="flagged",
                    findings=scan_res.findings,
                    content_preview=f"Prompt injection signature detected on {act}",
                    action_taken="flagged",
                )
                if act == "memory_remember":
                    return GatewayDecision(
                        allowed=False,
                        blocked=True,
                        requires_approval=False,
                        reason="Blocked: Potential prompt injection pattern detected in memory content.",
                        tier=TIER_HIGH,
                        risk_level="high",
                    )

        # 7. Tiered Approval Evaluation
        tier = self._determine_tier(act, params)
        perm_key = self._permission_key_for(act, params)
        fp = compute_action_fingerprint(act, params)

        if tier == TIER_TRIVIAL:
            return GatewayDecision(
                allowed=True,
                blocked=False,
                requires_approval=False,
                reason="Permitted action",
                tier=tier,
                risk_level="low",
                permission_key=perm_key,
                action_fingerprint=fp,
            )

        # Check explicit remembered rule (only non-HIGH tiers may use always_approve;
        # always_deny applies to every tier)
        rule = self._store.get_permission(perm_key)
        if rule:
            if rule.decision == DECISION_ALWAYS_DENY:
                self._safe_audit(
                    SecurityEventType.TOOL_BLOCKED,
                    source=source,
                    action=act,
                    status="denied",
                    content_preview=f"Denied by remembered rule {perm_key}",
                    action_taken="remembered_deny",
                )
                return GatewayDecision(
                    allowed=False,
                    blocked=True,
                    requires_approval=False,
                    reason=f"Blocked by your saved security rule for '{act}'.",
                    tier=tier,
                    risk_level="high",
                    permission_key=perm_key,
                    action_fingerprint=fp,
                )
            if rule.decision == DECISION_ALWAYS_APPROVE and tier in (TIER_LOW, TIER_MEDIUM):
                return GatewayDecision(
                    allowed=True,
                    blocked=False,
                    requires_approval=False,
                    reason="Permitted via remembered user approval",
                    tier=tier,
                    risk_level="medium",
                    permission_key=perm_key,
                    action_fingerprint=fp,
                )

        # If caller supplied an approved_id token, verify and consume single-use token
        if approved_id:
            consumed, msg = self._store.consume_approved(
                approved_id, expected_action_type=act, expected_fingerprint=fp
            )
            if consumed:
                return GatewayDecision(
                    allowed=True,
                    blocked=False,
                    requires_approval=False,
                    reason="Executed under verified approval token",
                    tier=tier,
                    risk_level="high" if tier == TIER_HIGH else "medium",
                    approval_id=approved_id,
                    permission_key=perm_key,
                    action_fingerprint=fp,
                )
            self._safe_audit(
                SecurityEventType.APPROVAL_REPLAY_BLOCKED,
                source=source,
                action=act,
                status="blocked",
                content_preview=f"Token rejection ({approved_id}): {msg}",
                action_taken="token_rejected",
            )
            return GatewayDecision(
                allowed=False,
                blocked=True,
                requires_approval=False,
                reason=f"Security token rejected: {msg}",
                tier=tier,
                risk_level="high",
                permission_key=perm_key,
                action_fingerprint=fp,
            )

        if bypass_approval_check:
            return GatewayDecision(
                allowed=True,
                blocked=False,
                requires_approval=True,
                reason=f"Requires confirmation ({tier})",
                tier=tier,
                risk_level="high" if tier == TIER_HIGH else "medium",
                permission_key=perm_key,
                action_fingerprint=fp,
                description=self._describe_action(act, params),
            )

        return GatewayDecision(
            allowed=False,
            blocked=False,
            requires_approval=True,
            reason=f"Explicit approval required before executing '{act}' (tier: {tier}).",
            tier=tier,
            risk_level="high" if tier == TIER_HIGH else "medium",
            permission_key=perm_key,
            action_fingerprint=fp,
            description=self._describe_action(act, params),
        )

    # ------------------------------------------------------------------
    # Unified Guarded Executor & Approval Lifecycle
    # ------------------------------------------------------------------

    def execute_guarded(
        self,
        action_type: str,
        params: Optional[Dict[str, Any]],
        executor_fn: Callable[[], Any],
        *,
        source: str = "system",
        approved_id: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        auto_stage_verbal: bool = True,
    ) -> Dict[str, Any]:
        """
        Unified execution gateway for ALL voice, chat, REST, streaming, and AI tool calls.
        Fail-closed: never invokes `executor_fn` unless policy allows or verified approval succeeds.
        """
        act = str(action_type or "").strip().lower()
        param_dict = dict(params or {})

        try:
            decision = self.check_action(
                act,
                param_dict,
                source=source,
                approved_id=approved_id,
            )
        except Exception as exc:
            self._safe_audit(
                SecurityEventType.GATEWAY_ERROR,
                source=source,
                action=act,
                status="blocked",
                content_preview=strip_credentials(str(exc)),
                action_taken="fail_closed_exception",
            )
            return {
                "handled": True,
                "action": "security_blocked",
                "success": False,
                "blocked": True,
                "speech_response": "Action blocked by security gateway error, sir.",
            }

        if decision.blocked:
            return {
                "handled": True,
                "action": "security_blocked",
                "success": False,
                "blocked": True,
                "reason": decision.reason,
                "speech_response": f"{decision.reason}",
            }

        if decision.requires_approval:
            pending = self._store.queue_action(
                act,
                decision.description or self._describe_action(act, param_dict),
                param_dict,
                decision.permission_key,
                decision.tier,
                source=source,
                ttl_seconds=ttl_seconds,
                action_fingerprint=decision.action_fingerprint,
            )
            with self._lock:
                self._executors[pending.id] = (pending.action_fingerprint, executor_fn)

            self._safe_audit(
                SecurityEventType.APPROVAL_REQUESTED,
                source=source,
                action=act,
                status="pending",
                content_preview=pending.description,
                action_taken=f"queued:{pending.id}",
                metadata={"approval_id": pending.id, "tier": pending.tier, "params": param_dict},
            )

            ws_payload = {
                "id": pending.id,
                "action_type": pending.action_type,
                "description": pending.description,
                "payload": pending.payload,
                "tier": pending.tier,
                "can_remember": pending.tier in (TIER_LOW, TIER_MEDIUM),
                "source": pending.source,
                "expires_at": pending.expires_at,
                "status": pending.status,
            }
            self._broadcast("approval_required", ws_payload)

            if auto_stage_verbal:
                try:
                    from ..automation.pending_actions import pending_action_manager

                    pending_action_manager.stage_security_approval(pending.id, pending.description)
                except Exception as exc:
                    logger.debug(f"Could not mirror verbal pending confirmation: {exc}")

            return {
                "handled": True,
                "action": "approval_required",
                "success": True,
                "requires_confirmation": True,
                "requires_approval": True,
                "approval_id": pending.id,
                "approval": ws_payload,
                "speech_response": (
                    f"Approval required: {pending.description}. "
                    f"Please approve on your HUD or say 'yes' to confirm, sir."
                ),
            }

        # Permitted -> run executor and audit safely
        try:
            result = executor_fn()
        except Exception as exc:
            self._safe_audit(
                SecurityEventType.TOOL_EXECUTED,
                source=source,
                action=act,
                status="error",
                content_preview=strip_credentials(str(exc)),
                action_taken="execution_error",
                metadata={"params": param_dict},
            )
            return {
                "handled": True,
                "action": act,
                "success": False,
                "error": strip_credentials(str(exc)),
                "speech_response": f"I attempted {act}, but encountered an error, sir.",
            }

        ok_flag = True
        if isinstance(result, dict):
            ok_flag = bool(result.get("success", True))
        self._safe_audit(
            SecurityEventType.TOOL_EXECUTED,
            source=source,
            action=act,
            status="success" if ok_flag else "failed",
            content_preview=strip_credentials(
                (result.get("speech_response", "") if isinstance(result, dict) else str(result))
            )[:220],
            action_taken="executed",
            metadata={"params": param_dict, "approval_id": approved_id},
        )
        return result

    def decide_and_execute(
        self,
        approval_id: str,
        decision: str,
        *,
        always: bool = False,
        source: str = "ui",
    ) -> Dict[str, Any]:
        """Resolve a pending approval via HUD/API/Voice and execute bound callback if approved."""
        dec = (decision or "").strip().lower()
        if self.is_emergency_stopped() and dec in ("approve", "approved", "allow", "yes"):
            self._safe_audit(
                SecurityEventType.TOOL_BLOCKED,
                source=source,
                action="approval_execute",
                status="blocked",
                content_preview=f"Cannot execute approval {approval_id} while Emergency Stop is active",
                action_taken="emergency_stop_block",
            )
            return {
                "success": False,
                "blocked": True,
                "status": "blocked",
                "reason": "Emergency Stop is active. Approval execution blocked.",
                "speech_response": "Blocked: Emergency Stop is active, sir.",
            }

        # Expire stale tokens before deciding and notify if expired
        expired_items = self._store.expire_stale()
        for item in expired_items:
            with self._lock:
                self._executors.pop(item.id, None)
            self._safe_audit(
                SecurityEventType.APPROVAL_EXPIRED,
                source=source,
                action=item.action_type,
                status="expired",
                content_preview=f"approval_id={item.id}",
                action_taken="expired",
            )
            self._broadcast(
                "approval_expired",
                {"id": item.id, "action_type": item.action_type, "status": STATUS_EXPIRED},
            )

        res = self._store.decide(approval_id, decision, always=always)
        if not res.get("ok"):
            reason = res.get("reason", "unknown")
            status = res.get("status", "error")
            return {
                "success": False,
                "status": status,
                "reason": reason,
                "speech_response": f"Approval could not be processed ({reason}), sir.",
            }

        pending: PendingApproval = res["action"]

        if res["status"] == STATUS_DENIED:
            with self._lock:
                self._executors.pop(approval_id, None)
            self._safe_audit(
                SecurityEventType.APPROVAL_DENIED,
                source=source,
                action=pending.action_type,
                status="denied",
                content_preview=pending.description,
                action_taken=f"denied:{approval_id}",
                metadata={"always": bool(res.get("remembered"))},
            )
            self._broadcast(
                "approval_resolved",
                {
                    "id": approval_id,
                    "action_type": pending.action_type,
                    "status": STATUS_DENIED,
                    "success": True,
                    "speech_response": f"Cancelled: {pending.description}, sir.",
                },
            )
            return {
                "success": True,
                "action": "approval_denied",
                "approval_id": approval_id,
                "status": STATUS_DENIED,
                "speech_response": f"Understood, sir. I cancelled that action.",
            }

        # Approved! Re-check Emergency Stop right before consuming & running
        if self.is_emergency_stopped():
            with self._lock:
                self._executors.pop(approval_id, None)
            return {
                "success": False,
                "blocked": True,
                "status": "blocked",
                "speech_response": "Blocked: Emergency Stop is active, sir.",
            }

        with self._lock:
            entry = self._executors.pop(approval_id, None)
        if not entry:
            return {
                "success": False,
                "status": "no_executor",
                "speech_response": "No live executor bound to this approval, sir. Please retry the command.",
            }

        bound_fp, fn = entry
        if bound_fp != pending.action_fingerprint:
            self._safe_audit(
                SecurityEventType.APPROVAL_REPLAY_BLOCKED,
                source=source,
                action=pending.action_type,
                status="blocked",
                content_preview=f"Executor fingerprint mismatch for {approval_id}",
                action_taken="replay_blocked",
            )
            return {
                "success": False,
                "blocked": True,
                "status": "fingerprint_mismatch",
                "speech_response": "Security mismatch: approved payload does not match queued action, sir.",
            }

        # Re-run full safety checks (SSRF, file policy, shell blocks, Emergency Stop) at execution time
        recheck = self.check_action(
            pending.action_type,
            pending.payload,
            source=source,
            approved_id=approval_id,
        )
        if not recheck.allowed:
            return {
                "success": False,
                "blocked": True,
                "status": "blocked",
                "reason": recheck.reason,
                "speech_response": recheck.reason,
            }

        self._safe_audit(
            SecurityEventType.APPROVAL_GRANTED,
            source=source,
            action=pending.action_type,
            status="approved",
            content_preview=pending.description,
            action_taken=f"approved:{approval_id}",
            metadata={"remembered": bool(res.get("remembered"))},
        )

        try:
            exec_res = fn()
        except Exception as exc:
            self._safe_audit(
                SecurityEventType.TOOL_EXECUTED,
                source=source,
                action=pending.action_type,
                status="error",
                content_preview=strip_credentials(str(exc)),
                action_taken="approved_execution_error",
            )
            exec_res = {
                "handled": True,
                "action": pending.action_type,
                "success": False,
                "error": strip_credentials(str(exc)),
                "speech_response": "Action was approved, but execution encountered an error, sir.",
            }

        ok_flag = bool(exec_res.get("success", True)) if isinstance(exec_res, dict) else True
        speech = (
            exec_res.get("speech_response", "Approved action executed, sir.")
            if isinstance(exec_res, dict)
            else str(exec_res)
        )
        self._safe_audit(
            SecurityEventType.TOOL_EXECUTED,
            source=source,
            action=pending.action_type,
            status="success" if ok_flag else "failed",
            content_preview=strip_credentials(speech)[:220],
            action_taken="executed_after_approval",
            metadata={"approval_id": approval_id},
        )
        self._broadcast(
            "approval_resolved",
            {
                "id": approval_id,
                "action_type": pending.action_type,
                "status": "executed",
                "success": ok_flag,
                "speech_response": speech,
            },
        )
        if isinstance(exec_res, dict):
            return {**exec_res, "approval_id": approval_id, "status": "executed"}
        return {"success": ok_flag, "result": exec_res, "approval_id": approval_id, "status": "executed"}

    def list_pending_approvals(self) -> list[Dict[str, Any]]:
        expired = self._store.expire_stale()
        for item in expired:
            with self._lock:
                self._executors.pop(item.id, None)
            self._broadcast(
                "approval_expired",
                {"id": item.id, "action_type": item.action_type, "status": STATUS_EXPIRED},
            )
        return [a.to_dict() for a in self._store.list_pending()]


security_gateway = SecurityGateway()

__all__ = [
    "SecurityGateway",
    "security_gateway",
    "GATEWAY_ALLOWLISTED_ACTIONS",
    "BLOCKED_DANGEROUS_PATTERNS",
    "HIGH_RISK_PATTERNS",
]
