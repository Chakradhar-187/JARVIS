"""
Autonomous Software Engineering Toolset for JARVIS Phase 6.

Adapts pure-Python file, unified diff patch (OpenJarvis `apply_patch.py`),
SQLite query (`db_query.py`), local Git (`git_tool.py`), and sandboxed
dependency/build/test/server tools — ALL enforced through Phase 5 `SecurityGateway`,
`ApprovalStore`, `AuditLogger`, and `InjectionScanner`.

Note: Arbitrary shell execution (`shell_exec`) stays disabled; only allowlisted
runners execute inside Windows Low-MIC + Restricted Token + Job Object isolation.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..security.approval_store import (
    STATUS_APPROVED,
    STATUS_CANCELLED,
    STATUS_DENIED,
    STATUS_EXPIRED,
)
from ..security.file_policy import is_sensitive_file, is_symlink_or_junction, validate_dev_workspace_path
from ..security.gateway import security_gateway
from ..security.injection_scanner import injection_scanner
from ..security.redaction import strip_credentials
from .git_ops import run_git_operation
from .process_manager import managed_process_manager
from .sandbox import windows_sandbox

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_PKG_TOKEN_RE = re.compile(r"^[a-zA-Z0-9@_./\-\^~=<>\[\]]{1,120}$")
_MAX_WRITE_BYTES = 2_097_152  # 2 MB cap per generated file
_NATIVE_CPP_NPM_PKGS = frozenset({"better-sqlite3", "sqlite3", "node-gyp", "bcrypt", "canvas", "sharp", "node-sass"})


@dataclass
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: List[str] = field(default_factory=list)


def parse_unified_patch(patch_text: str) -> Tuple[Optional[str], List[_Hunk]]:
    """Parse a single-file unified diff string cleanly (adapted from OpenJarvis apply_patch.py)."""
    lines = (patch_text or "").splitlines(keepends=False)
    target_path: Optional[str] = None
    hunks: List[_Hunk] = []
    cur: Optional[_Hunk] = None

    for line in lines:
        if line.startswith("--- "):
            continue
        if line.startswith("+++ "):
            part = line[4:].strip().split("\t")[0].strip()
            if part.startswith(("b/", "a/")):
                part = part[2:]
            if part not in ("/dev/null", "dev/null"):
                target_path = part
            continue
        m = _HUNK_HEADER_RE.match(line)
        if m:
            cur = _Hunk(
                old_start=int(m.group(1)),
                old_count=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_count=int(m.group(4)) if m.group(4) is not None else 1,
            )
            hunks.append(cur)
            continue
        if cur is not None:
            if line.startswith((" ", "+", "-")):
                cur.lines.append(line)
            elif line == "\\ No newline at end of file":
                continue
            elif line == "":
                cur.lines.append(" ")
    if not hunks:
        raise ValueError("Unified diff contains no valid @@ hunks.")
    return target_path, hunks


def apply_hunks_to_text(original: str, hunks: List[_Hunk]) -> str:
    """Apply unified diff hunks cleanly with strict line verification."""
    orig_lines = original.splitlines(keepends=False)
    delta_offset = 0
    lines = list(orig_lines)

    for hunk in hunks:
        expected_old = [hl[1:] for hl in hunk.lines if hl.startswith((" ", "-"))]
        replacement = [hl[1:] for hl in hunk.lines if hl.startswith((" ", "+"))]

        hint_idx = max(0, (hunk.old_start - 1) + delta_offset)
        matched_idx: Optional[int] = None

        if not expected_old:
            matched_idx = min(hint_idx, len(lines))
        else:
            # Check exact hint first, then scan window +-30 lines around hint
            search_indices = [hint_idx] + [
                cand
                for d in range(1, 35)
                for cand in (hint_idx - d, hint_idx + d)
                if 0 <= cand <= len(lines) - len(expected_old)
            ]
            for idx in search_indices:
                if lines[idx : idx + len(expected_old)] == expected_old:
                    matched_idx = idx
                    break

        if matched_idx is None:
            raise ValueError(
                f"Hunk at line {hunk.old_start} did not match target file contents."
            )

        lines[matched_idx : matched_idx + len(expected_old)] = replacement
        delta_offset += len(replacement) - len(expected_old)

    result = "\n".join(lines)
    if original.endswith("\n") or result:
        result += "\n"
    return result


# Unified tool specs shared between Gemini function declarations and Groq OpenAI tool definitions
PHASE6_TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "name": "dev_list_dir",
        "description": "Inspect files and folders inside the project workspace directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside project (default '.')."},
                "max_depth": {"type": "integer", "description": "Directory tree depth (default 3, max 5)."},
            },
            "required": [],
        },
    },
    {
        "name": "dev_create_dir",
        "description": "Create a directory (and missing parents) strictly inside the project workspace.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative directory path inside workspace."}},
            "required": ["path"],
        },
    },
    {
        "name": "dev_read_file",
        "description": "Read a file inside the workspace with line numbers (max 300 lines per read).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                "end_line": {"type": "integer", "description": "1-based inclusive end line (default 250)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "dev_write_file",
        "description": "Create or overwrite a source/config/test file strictly inside the project workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "content": {"type": "string", "description": "Complete text contents of the file."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "dev_edit_file",
        "description": "Replace an exact text snippet inside an existing workspace file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace."},
                "target": {"type": "string", "description": "Exact existing text to replace."},
                "replacement": {"type": "string", "description": "New text replacement."},
            },
            "required": ["path", "target", "replacement"],
        },
    },
    {
        "name": "dev_apply_patch",
        "description": "Apply a unified diff patch (--- / +++ / @@ hunks) to a workspace file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path (if omitted, uses +++ header)."},
                "patch_text": {"type": "string", "description": "Unified diff string with @@ hunks."},
            },
            "required": ["patch_text"],
        },
    },
    {
        "name": "dev_delete_file",
        "description": "Delete a non-essential file inside the project workspace (requires explicit user approval).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative file path inside workspace."}},
            "required": ["path"],
        },
    },
    {
        "name": "dev_sqlite_query",
        "description": "Create tables, insert/update rows, or run SELECT queries on a SQLite database inside the project workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "db_path": {"type": "string", "description": "Relative path to .db/.sqlite file inside workspace."},
                "sql": {"type": "string", "description": "SQL statement(s) to execute."},
                "read_only": {"type": "boolean", "description": "Set true for SELECT/PRAGMA-only queries."},
            },
            "required": ["db_path", "sql"],
        },
    },
    {
        "name": "dev_git_inspect",
        "description": "Pure-Python Dulwich Git inside the workspace (`init`, `status`, `diff`, `log`, `add`, `commit`; zero hooks).",
        "parameters": {
            "type": "object",
            "properties": {
                "subcommand": {"type": "string", "enum": ["init", "status", "diff", "log", "add", "commit"]},
                "working_dir": {"type": "string", "description": "Relative subdir (default '.')."},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Optional paths for `add`."},
                "message": {"type": "string", "description": "Commit message for `commit`."},
                "limit": {"type": "integer", "description": "Max commits for `log` (default 10)."},
            },
            "required": ["subcommand"],
        },
    },
    {
        "name": "dev_install_deps",
        "description": "Install approved npm (--ignore-scripts) or pip (--only-binary :all:) packages inside Windows AppContainer (requires approval).",
        "parameters": {
            "type": "object",
            "properties": {
                "ecosystem": {"type": "string", "enum": ["npm", "pip"]},
                "packages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Packages (empty installs from package.json for npm or requirements.txt for pip).",
                },
                "working_dir": {"type": "string", "description": "Relative subdir (e.g. 'backend', 'frontend', '.')."},
                "save_dev": {"type": "boolean", "description": "For npm: install as devDependencies (-D)."},
            },
            "required": ["ecosystem", "packages"],
        },
    },
    {
        "name": "dev_run_command",
        "description": "Run allowlisted commands (`node`, `npm`, `npx`, `python`, `pytest`) inside Windows AppContainer (e.g. npm run build, pytest, vite, tsc).",
        "parameters": {
            "type": "object",
            "properties": {
                "runner": {"type": "string", "enum": ["node", "npm", "npx", "python", "pytest"]},
                "args": {"type": "array", "items": {"type": "string"}, "description": "Structured argv list (e.g. ['run', 'build'] or ['-q'])."},
                "working_dir": {"type": "string", "description": "Relative directory inside workspace (default '.')."},
                "timeout_sec": {"type": "integer", "description": "Execution timeout up to 300 seconds (default 90)."},
            },
            "required": ["runner", "args"],
        },
    },
    {
        "name": "dev_start_server",
        "description": "Start an isolated Node.js or Python FastAPI/ASGI server inside Zero-Capability Windows AppContainer and wait for readiness on 127.0.0.1.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Server label (e.g. 'backend-api' or 'frontend-ui')."},
                "runner": {"type": "string", "enum": ["node", "python"]},
                "args": {"type": "array", "items": {"type": "string"}, "description": "Command arguments (e.g. ['src/server.js'] or ['main.py'])."},
                "working_dir": {"type": "string", "description": "Relative working directory inside workspace."},
                "port": {"type": "integer", "description": "Port number (pass 0 to auto-allocate a free port, injected as env PORT)."},
                "health_path": {"type": "string", "description": "HTTP path to poll for readiness (default '/')."},
                "extra_env": {
                    "type": "string",
                    "description": "Optional JSON object string of non-secret env vars, e.g. '{\"API_URL\":\"http://127.0.0.1:5181\"}'.",
                },
            },
            "required": ["name", "runner", "args"],
        },
    },
    {
        "name": "dev_check_server",
        "description": "Execute an HTTP GET/POST/PUT/PATCH/DELETE probe against a local running dev server (127.0.0.1 / localhost) to verify backend/frontend functionality.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Local HTTP URL (e.g. http://127.0.0.1:5180/api/tasks)."},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "json_body": {
                    "type": "string",
                    "description": "Optional JSON payload string for POST/PUT/PATCH, e.g. '{\"title\":\"Buy milk\",\"priority\":\"high\"}'.",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "dev_stop_server",
        "description": "Stop a running managed dev server by server_id.",
        "parameters": {
            "type": "object",
            "properties": {"server_id": {"type": "string"}},
            "required": ["server_id"],
        },
    },
    {
        "name": "dev_open_preview",
        "description": "Open the verified running localhost website in the user's browser window.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Verified active http://127.0.0.1:<port> URL."}},
            "required": ["url"],
        },
    },
]


class DevToolExecutor:
    """Executes Phase 6 coding tools strictly inside an approved project workspace."""

    def __init__(
        self,
        project_root: Path,
        *,
        owner_task_id: str = "",
        auto_wait_approval: bool = True,
        approval_wait_timeout_sec: float = 240.0,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_approval_wait: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_file_changed: Optional[Callable[[str, str], None]] = None,
        on_terminal_line: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.project_root = project_root.resolve(strict=False)
        self.owner_task_id = owner_task_id
        self.auto_wait_approval = auto_wait_approval
        self.approval_wait_timeout_sec = approval_wait_timeout_sec
        self.cancel_check = cancel_check
        self.on_approval_wait = on_approval_wait
        self.on_file_changed = on_file_changed
        self.on_terminal_line = on_terminal_line
        self.changed_files: List[str] = []
        self.started_servers: List[Dict[str, Any]] = []

    def _resolve_rel(self, rel_or_abs: str, *, must_exist: bool = False) -> Tuple[bool, str, Optional[Path]]:
        raw = (rel_or_abs or ".").strip()
        if not raw or "\x00" in raw:
            return False, "Empty or invalid path.", None
        # Resolve relative paths against project_root cleanly
        cand = Path(raw)
        if not cand.is_absolute():
            cand = self.project_root / raw
        return validate_dev_workspace_path(cand, project_root=self.project_root, must_exist=must_exist)

    def _record_file(self, action_kind: str, resolved_path: Path) -> None:
        try:
            rel = str(resolved_path.relative_to(self.project_root))
        except Exception:
            rel = str(resolved_path)
        if rel not in self.changed_files:
            self.changed_files.append(rel)
        if self.on_file_changed:
            try:
                self.on_file_changed(action_kind, rel)
            except Exception:
                pass

    def _emit_log(self, msg: str) -> None:
        if self.on_terminal_line:
            try:
                self.on_terminal_line(strip_credentials(msg)[:500])
            except Exception:
                pass

    def _run_guarded(
        self,
        gateway_action: str,
        policy_params: Dict[str, Any],
        executor_fn: Callable[[], Dict[str, Any]],
        *,
        approved_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute tool through SecurityGateway, optionally waiting on live HUD approval."""
        params = {"project_root": str(self.project_root), **policy_params}

        done_event = threading.Event()
        holder: Dict[str, Any] = {}

        def _wrapped_exec():
            res = executor_fn()
            holder["result"] = res
            done_event.set()
            return res

        res = security_gateway.execute_guarded(
            gateway_action,
            params,
            _wrapped_exec,
            source="phase6_agent",
            approved_id=approved_id,
            auto_stage_verbal=True,
        )

        if not res.get("requires_approval"):
            return res

        aid = res.get("approval_id", "")
        if not self.auto_wait_approval:
            return {
                "success": False,
                "requires_approval": True,
                "approval_id": aid,
                "approval": res.get("approval"),
                "error": res.get("speech_response", "Explicit user approval required."),
            }

        if self.on_approval_wait:
            try:
                self.on_approval_wait(res.get("approval") or {"id": aid, "action_type": gateway_action})
            except Exception:
                pass

        deadline = time.time() + self.approval_wait_timeout_sec
        while time.time() < deadline:
            if security_gateway.is_emergency_stopped() or (self.cancel_check and self.cancel_check()):
                return {"success": False, "blocked": True, "error": "Aborted by Emergency Stop or cancellation."}
            if done_event.is_set():
                return holder.get("result") or {"success": True}
            item = security_gateway._store.get_action(aid)
            if item:
                if item.status == STATUS_DENIED:
                    return {"success": False, "denied": True, "error": f"User denied '{gateway_action}' (approval {aid})."}
                if item.status == STATUS_EXPIRED:
                    return {"success": False, "error": f"Approval {aid} expired without decision."}
                if item.status == STATUS_CANCELLED:
                    return {"success": False, "blocked": True, "error": f"Approval {aid} cancelled."}
                if item.status == STATUS_APPROVED and not done_event.is_set():
                    # If external API marked approved without executing yet, trigger decide_and_execute safely
                    exec_res = security_gateway.decide_and_execute(aid, "approve", source="phase6_wait")
                    if done_event.is_set():
                        return holder.get("result") or exec_res
                    return exec_res
            time.sleep(0.25)

        return {"success": False, "error": f"Timed out waiting for approval {aid}."}

    # ------------------------------------------------------------------
    # Tool Dispatcher
    # ------------------------------------------------------------------

    def execute(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatch one Phase 6 tool call strictly through SecurityGateway."""
        if security_gateway.is_emergency_stopped() or (self.cancel_check and self.cancel_check()):
            return {"success": False, "blocked": True, "error": "Blocked by Emergency Stop / cancellation."}

        a = dict(args or {})

        # Explicit fail-closed rejection if model attempts deprecated shell_exec name
        if tool_name in ("shell_exec", "dev_shell_exec"):
            return self._run_guarded("dev_shell_exec", a, lambda: {"success": False})

        handler_map = {
            "dev_list_dir": self._tool_list_dir,
            "dev_create_dir": self._tool_create_dir,
            "dev_read_file": self._tool_read_file,
            "dev_write_file": self._tool_write_file,
            "dev_edit_file": self._tool_edit_file,
            "dev_apply_patch": self._tool_apply_patch,
            "dev_delete_file": self._tool_delete_file,
            "dev_sqlite_query": self._tool_sqlite_query,
            "dev_git_inspect": self._tool_git_inspect,
            "dev_install_deps": self._tool_install_deps,
            "dev_run_command": self._tool_run_command,
            "dev_start_server": self._tool_start_server,
            "dev_check_server": self._tool_check_server,
            "dev_stop_server": self._tool_stop_server,
            "dev_open_preview": self._tool_open_preview,
        }
        fn = handler_map.get(tool_name)
        if not fn:
            # Gate unknown tool names through SecurityGateway fail-closed
            return security_gateway.execute_guarded(tool_name, a, lambda: {"success": False}, source="phase6_agent")

        return fn(a)

    # ------------------------------------------------------------------
    # Tool Implementations
    # ------------------------------------------------------------------

    def _tool_list_dir(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or ".")
        max_depth = max(1, min(int(a.get("max_depth") or 3), 5))
        ok, reason, target = self._resolve_rel(rel, must_exist=True)
        if not ok or target is None:
            return self._run_guarded("dev_list_dir", {"path": rel}, lambda: {"success": False, "error": reason})

        def _exec():
            if not target.is_dir():
                return {"success": False, "error": f"Not a directory: {rel}"}
            lines: List[str] = []
            skip = {"node_modules", ".git", ".jarvis_sandbox", ".venv", "__pycache__", "dist"}

            def _walk(cur: Path, depth: int):
                if len(lines) >= 200 or depth > max_depth:
                    return
                try:
                    entries = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
                except OSError:
                    return
                for entry in entries:
                    if is_symlink_or_junction(entry) or is_sensitive_file(entry):
                        continue
                    r = str(entry.relative_to(self.project_root)).replace("\\", "/")
                    if entry.is_dir():
                        lines.append(f"[DIR]  {r}/")
                        if entry.name not in skip and depth < max_depth:
                            _walk(entry, depth + 1)
                    else:
                        lines.append(f"[FILE] {r} ({entry.stat().st_size} B)")

            _walk(target, 1)
            return {"success": True, "entries": lines, "content": "\n".join(lines) or "(empty directory)"}

        return self._run_guarded("dev_list_dir", {"path": str(target)}, _exec)

    def _tool_create_dir(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or "").strip()
        ok, reason, target = self._resolve_rel(rel, must_exist=False)
        if not ok or target is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            target.mkdir(parents=True, exist_ok=True)
            self._emit_log(f"[MKDIR] {target.relative_to(self.project_root)}")
            return {"success": True, "path": str(target), "content": f"Directory ready: {rel}"}

        return self._run_guarded("dev_create_dir", {"path": str(target)}, _exec)

    def _tool_read_file(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or "").strip()
        ok, reason, target = self._resolve_rel(rel, must_exist=True)
        if not ok or target is None:
            return {"success": False, "blocked": True, "error": reason}
        start_ln = max(1, int(a.get("start_line") or 1))
        end_ln = max(start_ln, min(int(a.get("end_line") or (start_ln + 249)), start_ln + 349))

        def _exec():
            if not target.is_file():
                return {"success": False, "error": f"File not found: {rel}"}
            raw = target.read_text(encoding="utf-8", errors="replace")
            all_lines = raw.splitlines()
            slice_lines = all_lines[start_ln - 1 : end_ln]
            numbered = "\n".join(f"{start_ln + i}: {ln}" for i, ln in enumerate(slice_lines))
            scan = injection_scanner.wrap_untrusted(f"workspace_file:{rel}", numbered)
            return {
                "success": True,
                "path": rel,
                "total_lines": len(all_lines),
                "content": scan["wrapped_text"] if not scan["clean"] else numbered,
                "injection_detected": not scan["clean"],
            }

        return self._run_guarded("dev_read_file", {"path": str(target)}, _exec)

    def _tool_write_file(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or "").strip()
        content = a.get("content")
        if content is None:
            return {"success": False, "error": "Missing content."}
        if len(str(content).encode("utf-8")) > _MAX_WRITE_BYTES:
            return {"success": False, "error": "File content exceeds 2 MB limit."}
        ok, reason, target = self._resolve_rel(rel, must_exist=False)
        if not ok or target is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
            self._record_file("write", target)
            self._emit_log(f"[WRITE] {rel} ({len(str(content))} chars)")
            return {
                "success": True,
                "path": rel,
                "bytes": target.stat().st_size,
                "content": f"Wrote {len(str(content))} chars to {rel}.",
            }

        return self._run_guarded("dev_write_file", {"path": str(target)}, _exec)

    def _tool_edit_file(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or "").strip()
        target_str = str(a.get("target") or "")
        replacement = str(a.get("replacement") or "")
        if not target_str:
            return {"success": False, "error": "Empty target snippet."}
        ok, reason, fpath = self._resolve_rel(rel, must_exist=True)
        if not ok or fpath is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            text = fpath.read_text(encoding="utf-8", errors="replace")
            if target_str not in text:
                return {"success": False, "error": f"Target snippet not found verbatim in '{rel}'. Read file first."}
            updated = text.replace(target_str, replacement, 1)
            fpath.write_text(updated, encoding="utf-8")
            self._record_file("edit", fpath)
            self._emit_log(f"[EDIT]  {rel}")
            return {"success": True, "path": rel, "content": f"Updated {rel} cleanly."}

        return self._run_guarded("dev_edit_file", {"path": str(fpath)}, _exec)

    def _tool_apply_patch(self, a: Dict[str, Any]) -> Dict[str, Any]:
        patch_text = str(a.get("patch_text") or "")
        if not patch_text.strip():
            return {"success": False, "error": "Empty patch_text."}
        try:
            header_path, hunks = parse_unified_patch(patch_text)
        except ValueError as ve:
            return {"success": False, "error": str(ve)}
        rel = str(a.get("path") or header_path or "").strip()
        if not rel:
            return {"success": False, "error": "No target path in arguments or +++ header."}
        ok, reason, fpath = self._resolve_rel(rel, must_exist=True)
        if not ok or fpath is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            orig = fpath.read_text(encoding="utf-8", errors="replace")
            try:
                patched = apply_hunks_to_text(orig, hunks)
            except ValueError as ve:
                return {"success": False, "error": str(ve)}
            fpath.write_text(patched, encoding="utf-8")
            self._record_file("patch", fpath)
            self._emit_log(f"[PATCH] {rel} ({len(hunks)} hunk(s))")
            return {"success": True, "path": rel, "content": f"Applied {len(hunks)} hunk(s) to {rel}."}

        return self._run_guarded("dev_apply_patch", {"path": str(fpath)}, _exec)

    def _tool_delete_file(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel = str(a.get("path") or "").strip()
        ok, reason, fpath = self._resolve_rel(rel, must_exist=True)
        if not ok or fpath is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            if not fpath.is_file():
                return {"success": False, "error": f"File not found: {rel}"}
            fpath.unlink()
            self._record_file("delete", fpath)
            self._emit_log(f"[DEL]   {rel}")
            return {"success": True, "path": rel, "content": f"Deleted {rel}."}

        return self._run_guarded(
            "dev_delete_file",
            {"path": str(fpath)},
            _exec,
            approved_id=a.get("approved_id"),
        )

    def _tool_sqlite_query(self, a: Dict[str, Any]) -> Dict[str, Any]:
        rel_db = str(a.get("db_path") or "").strip()
        sql = str(a.get("sql") or "").strip()
        read_only = bool(a.get("read_only", False))
        if not sql:
            return {"success": False, "error": "No SQL statement provided."}
        if re.search(r"\b(?:ATTACH|LOAD_EXTENSION)\b", sql, re.IGNORECASE):
            return {"success": False, "blocked": True, "error": "Blocked: ATTACH/LOAD_EXTENSION is disallowed."}

        ok, reason, db_file = self._resolve_rel(rel_db, must_exist=read_only)
        if not ok or db_file is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            if read_only:
                first_kw = sql.lstrip().split(None, 1)[0].upper()
                if first_kw not in ("SELECT", "PRAGMA", "EXPLAIN", "WITH"):
                    return {"success": False, "error": "Write statement rejected in read_only mode."}
            db_file.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_file), timeout=10.0)
            try:
                cur = conn.cursor()
                statements = [s.strip() for s in sql.split(";") if s.strip()]
                if len(statements) > 1 and not read_only:
                    conn.executescript(sql)
                    conn.commit()
                    self._record_file("sqlite", db_file)
                    return {"success": True, "content": f"Executed {len(statements)} SQL statements on {rel_db}."}

                cur.execute(sql)
                if cur.description:
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchmany(100)
                    lines = [" | ".join(cols), "-+-".join("-" * len(c) for c in cols)]
                    for r in rows:
                        lines.append(" | ".join(str(x) for x in r))
                    return {"success": True, "rows": len(rows), "columns": cols, "content": "\n".join(lines)}
                conn.commit()
                self._record_file("sqlite", db_file)
                return {
                    "success": True,
                    "rowcount": cur.rowcount,
                    "content": f"SQL executed on {rel_db} (rows affected: {cur.rowcount}).",
                }
            finally:
                conn.close()

        return self._run_guarded("dev_sqlite_query", {"db_path": str(db_file), "text": sql[:120]}, _exec)

    def _tool_git_inspect(self, a: Dict[str, Any]) -> Dict[str, Any]:
        subcmd = str(a.get("subcommand") or "status").strip().lower()
        rel_dir = str(a.get("working_dir") or ".")
        paths = [str(x) for x in (a.get("paths") or []) if str(x).strip()] or None
        msg = str(a.get("message") or "")
        limit = int(a.get("limit") or 10)
        ok, reason, cwd_path = self._resolve_rel(rel_dir, must_exist=True)
        if not ok or cwd_path is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            return run_git_operation(
                self.project_root,
                subcmd,
                paths=paths,
                message=msg,
                limit=limit,
            )

        return self._run_guarded(
            "dev_git_inspect",
            {"cwd": str(cwd_path), "subcommand": subcmd},
            _exec,
        )

    def _tool_install_deps(self, a: Dict[str, Any]) -> Dict[str, Any]:
        eco = str(a.get("ecosystem") or "").strip().lower()
        pkgs = [str(p).strip() for p in (a.get("packages") or []) if str(p).strip()]
        rel_dir = str(a.get("working_dir") or ".")
        save_dev = bool(a.get("save_dev", False))
        if eco not in ("npm", "pip"):
            return {"success": False, "error": f"Unsupported package ecosystem: {eco}"}
        for p in pkgs:
            if not _PKG_TOKEN_RE.match(p) or p.startswith("-"):
                return {"success": False, "blocked": True, "error": f"Rejected unsafe package spec: {p}"}

        ok, reason, cwd_path = self._resolve_rel(rel_dir, must_exist=True)
        if not ok or cwd_path is None:
            return {"success": False, "blocked": True, "error": reason}

        if eco == "npm":
            base_names = {p.split("@", 1)[0].lower() if not p.startswith("@") else p.lower() for p in pkgs}
            bad_native = base_names & _NATIVE_CPP_NPM_PKGS
            if bad_native:
                return {
                    "success": False,
                    "blocked": True,
                    "error": (
                        f"Disabled native C++ npm packages {sorted(bad_native)}: Visual Studio C++ Build Tools "
                        "were not installed. Use Node built-in `node:sqlite` (`DatabaseSync`) or pure-JS alternatives instead."
                    ),
                }
            cmd_args = ["install", "--ignore-scripts", "--no-audit", "--no-fund", "--no-update-notifier"]
            if save_dev:
                cmd_args.append("-D")
            cmd_args.extend(pkgs)
            runner = "npm"
        else:
            if not windows_sandbox.find_appcontainer_python():
                return {
                    "success": False,
                    "blocked": True,
                    "error": "Blocked: No AppContainer-compatible All-Users Python runtime found for pip.",
                }
            pip_pkgs = list(pkgs)
            if not pip_pkgs:
                req_file = cwd_path / "requirements.txt"
                if not req_file.exists():
                    return {"success": False, "error": "No packages provided and requirements.txt not found."}
                for raw_line in req_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = raw_line.split("#", 1)[0].strip()
                    if not line:
                        continue
                    if not _PKG_TOKEN_RE.match(line) or line.startswith("-"):
                        return {"success": False, "blocked": True, "error": f"Rejected unsafe requirements.txt entry: {line!r}"}
                    pip_pkgs.append(line)
                if not pip_pkgs:
                    return {"success": False, "error": "requirements.txt contains no installable packages."}
            cmd_args = ["install", "--only-binary", ":all:", "--no-build-isolation", *pip_pkgs]
            runner = "pip"

        def _exec():
            if eco == "pip" and not (self.project_root / ".venv" / "Scripts" / "python.exe").exists():
                self._emit_log("[VENV] Creating isolated workspace .venv inside AppContainer...")
                venv_res = managed_process_manager.run_command(
                    "python",
                    ["-m", "venv", ".venv"],
                    self.project_root,
                    timeout_sec=120,
                    project_root=self.project_root,
                    cancel_fn=self.cancel_check,
                    allow_internet=False,
                )
                if not venv_res.get("success"):
                    return {
                        "success": False,
                        "returncode": venv_res.get("returncode", -1),
                        "error": f"Failed creating workspace .venv: {(venv_res.get('stderr') or venv_res.get('stdout') or '')[-1500:]}",
                    }
                # Ensure pip inside .venv has writable workspace ACLs via existing profile
                self._emit_log("[VENV] Workspace .venv ready.")

            self._emit_log(f"[INSTALL] {runner} {' '.join(cmd_args)} in {rel_dir}")
            res = managed_process_manager.run_command(
                runner,
                cmd_args,
                cwd_path,
                timeout_sec=240,
                project_root=self.project_root,
                cancel_fn=self.cancel_check,
                allow_internet=True,
            )
            raw_out = (res["stdout"] + "\n" + res["stderr"]).strip()
            scan = injection_scanner.wrap_untrusted(f"package_install:{eco}", raw_out[-6000:])
            return {
                "success": res["success"],
                "returncode": res["returncode"],
                "content": scan["wrapped_text"] if not scan["clean"] else (raw_out[-6000:] or "Install completed."),
                "injection_detected": not scan["clean"],
                "isolation_mode": res.get("isolation_mode"),
            }

        return self._run_guarded(
            "dev_install_deps",
            {"cwd": str(cwd_path), "ecosystem": eco, "packages": pkgs},
            _exec,
            approved_id=a.get("approved_id"),
        )

    def _tool_run_command(self, a: Dict[str, Any]) -> Dict[str, Any]:
        runner = str(a.get("runner") or "").strip().lower()
        args = [str(x) for x in (a.get("args") or [])]
        rel_dir = str(a.get("working_dir") or ".")
        timeout_sec = max(1, min(int(a.get("timeout_sec") or 45), 300))

        # Prevent sneaking `npm install` or `pip install` past explicit dev_install_deps ApprovalStore gate!
        if runner == "npm" and args and args[0].lower() in ("install", "i", "add", "ci", "uninstall", "rm"):
            return {
                "success": False,
                "blocked": True,
                "error": "Use dev_install_deps tool so dependency installation receives explicit user approval.",
            }
        if runner == "pip" or (runner == "python" and len(args) >= 2 and args[0] == "-m" and args[1].lower() == "pip"):
            return {
                "success": False,
                "blocked": True,
                "error": "Use dev_install_deps tool so package installation receives explicit user approval.",
            }

        ok, reason, cwd_path = self._resolve_rel(rel_dir, must_exist=True)
        if not ok or cwd_path is None:
            return {"success": False, "blocked": True, "error": reason}

        ok_argv, argv_reason, _ = windows_sandbox.resolve_allowlisted_argv(
            runner, args, cwd_path, project_root=self.project_root
        )
        if not ok_argv:
            return {"success": False, "blocked": True, "error": argv_reason}

        def _exec():
            self._emit_log(f"[RUN] {runner} {' '.join(args)} (in {rel_dir})")
            res = managed_process_manager.run_command(
                runner,
                args,
                cwd_path,
                timeout_sec=timeout_sec,
                project_root=self.project_root,
                cancel_fn=self.cancel_check,
            )
            combined = (res["stdout"] + "\n" + res["stderr"]).strip()
            for line in combined.splitlines()[-6:]:
                self._emit_log(f"  {line}")
            scan = injection_scanner.wrap_untrusted(f"terminal:{runner}", combined[-6000:])
            return {
                "success": res["success"],
                "returncode": res["returncode"],
                "timed_out": res["timed_out"],
                "isolation_mode": res.get("isolation_mode"),
                "content": scan["wrapped_text"] if not scan["clean"] else (combined[-6000:] or f"Exited with code {res['returncode']}."),
            }

        return self._run_guarded(
            "dev_run_command",
            {"cwd": str(cwd_path), "runner": runner, "args": args},
            _exec,
        )

    def _tool_start_server(self, a: Dict[str, Any]) -> Dict[str, Any]:
        name = str(a.get("name") or "dev-server").strip()
        runner = str(a.get("runner") or "").strip().lower()
        args = [str(x) for x in (a.get("args") or [])]
        rel_dir = str(a.get("working_dir") or ".")
        port = int(a.get("port") or 0)
        if port <= 0:
            port = managed_process_manager.find_free_port()
        health_path = str(a.get("health_path") or "/")
        raw_env = a.get("extra_env")
        extra_env = None
        if isinstance(raw_env, dict):
            extra_env = raw_env
        elif isinstance(raw_env, str) and raw_env.strip():
            try:
                import json as _j
                parsed_env = _j.loads(raw_env)
                if isinstance(parsed_env, dict):
                    extra_env = parsed_env
            except Exception:
                extra_env = None

        ok, reason, cwd_path = self._resolve_rel(rel_dir, must_exist=True)
        if not ok or cwd_path is None:
            return {"success": False, "blocked": True, "error": reason}

        def _exec():
            res = managed_process_manager.start_server(
                name,
                runner,
                args,
                cwd_path,
                port=port,
                health_path=health_path,
                ready_timeout_sec=18.0,
                project_root=self.project_root,
                owner_task_id=self.owner_task_id,
                extra_env=extra_env,
            )
            if res.get("server_id"):
                self.started_servers.append(
                    {"server_id": res["server_id"], "name": name, "url": res.get("url"), "port": port}
                )
            self._emit_log(f"[SERVER] {res.get('message') or res.get('error')}")
            return {
                "success": bool(res.get("success")),
                "server_id": res.get("server_id"),
                "url": res.get("url"),
                "port": res.get("port", port),
                "isolation_mode": res.get("isolation_mode"),
                "content": (
                    f"{res.get('message')}\nstdout:\n{res.get('stdout', '')[-1200:]}\nstderr:\n{res.get('stderr', '')[-1200:]}"
                    if res.get("success")
                    else f"{res.get('error')}\nstdout:\n{res.get('stdout', '')[-1200:]}\nstderr:\n{res.get('stderr', '')[-1200:]}"
                ),
            }

        return self._run_guarded("dev_start_server", {"cwd": str(cwd_path), "runner": runner, "port": port}, _exec)

    def _tool_check_server(self, a: Dict[str, Any]) -> Dict[str, Any]:
        url = str(a.get("url") or "").strip()
        method = str(a.get("method") or "GET").upper()
        raw_body = a.get("json_body")
        json_body = None
        if isinstance(raw_body, dict):
            json_body = raw_body
        elif isinstance(raw_body, str) and raw_body.strip():
            try:
                import json as _j
                parsed_b = _j.loads(raw_body)
                if isinstance(parsed_b, dict):
                    json_body = parsed_b
            except Exception:
                json_body = None

        def _exec():
            res = managed_process_manager.check_health(url, timeout_sec=6.0, method=method, json_body=json_body)
            return {
                "success": bool(res.get("success")),
                "status": res.get("status"),
                "content": (
                    f"HTTP {res.get('status')} {method} {url}\nBody:\n{res.get('body_preview', '')}"
                    if res.get("success")
                    else f"Check failed ({res.get('status', 'err')}): {res.get('error')} {res.get('body_preview', '')}"
                ),
            }

        return self._run_guarded("dev_check_server", {"url": url}, _exec)

    def _tool_stop_server(self, a: Dict[str, Any]) -> Dict[str, Any]:
        sid = str(a.get("server_id") or "").strip()
        return self._run_guarded(
            "dev_stop_server",
            {"server_id": sid},
            lambda: managed_process_manager.stop_server(sid),
        )

    def _tool_open_preview(self, a: Dict[str, Any]) -> Dict[str, Any]:
        url = str(a.get("url") or "").strip()

        def _exec():
            if not managed_process_manager.is_managed_url(url):
                return {"success": False, "error": f"Preview URL '{url}' does not match any active managed dev server."}
            try:
                from ..automation.gmail_service import gmail_service

                res = gmail_service._open_url_foreground_chrome(url, target_desc="JARVIS Dev App")
                if res.get("success"):
                    return {"success": True, "url": url, "content": f"Opened live app {url} in Chrome browser."}
            except Exception:
                pass
            import webbrowser

            webbrowser.open(url)
            return {"success": True, "url": url, "content": f"Opened live app {url} in default browser."}

        return self._run_guarded("dev_open_preview", {"url": url}, _exec)


__all__ = [
    "PHASE6_TOOL_SPECS",
    "DevToolExecutor",
    "parse_unified_patch",
    "apply_hunks_to_text",
]
