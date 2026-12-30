"""
JARVIS Phase 6 Autonomous Software Engineering Orchestrator & ReAct Engine.

Adapts OpenJarvis's `OrchestratorAgent` (multi-turn native tool-calling loop),
`NativeReActAgent` (structured Thought/Action/Action Input/Final Answer protocol),
and `LoopGuard` into a bounded, error-recovering, telemetry-emitting engineering
agent powered by JARVIS's existing Gemini and Groq providers and enforced by
Phase 5 SecurityGateway, ApprovalStore, AuditLogger, and Emergency Stop.

Adapted in pure Python from OpenJarvis (Apache License 2.0).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from ..config import settings
from ..security.audit import audit_logger
from ..security.file_policy import get_approved_dev_roots, register_approved_dev_root
from ..security.gateway import security_gateway
from ..security.redaction import strip_credentials
from ..security.types import SecurityEventType
from ..services.ai_failover import ai_failover
from ..services.gemini_service import gemini_service, get_ordered_models, is_model_hard_skipped, record_model_error
from ..services.groq_service import groq_service
from .coding_tools import PHASE6_TOOL_SPECS, DevToolExecutor
from .loop_guard import LoopGuard, LoopGuardConfig
from .process_manager import managed_process_manager
from .sandbox import windows_sandbox

logger = logging.getLogger("jarvis.phase6.agent")

ORCHESTRATOR_SYSTEM_PROMPT = """\
You are J.A.R.V.I.S. Autonomous Software Engineering Agent on Windows 11 inside `{workspace_dir}`.
You have real filesystem, patch, SQLite, Dulwich Git, AppContainer build/test, server pipe-bridge, and HTTP probe tools.

PLATFORM RUNTIME FACTS:
- Windows AppContainer isolation with `node:sqlite` (`DatabaseSync` built into Node 24) & Python `sqlite3` (NO Visual Studio C++ Build Tools; NEVER add `better-sqlite3`, native `sqlite3` npm packages, or `node:sqlite` into `package.json`).
- `dev_install_deps`: `npm` (`--ignore-scripts` in internet AppContainer) & `pip` (creates `.venv`, installs `--only-binary :all:` wheels in internet AppContainer).
- `dev_run_command`: Zero-Cap AppContainer supports `node`, `npm` (`run`/`test`/`build`), `npx` (`--no-install`), `python`, and `pytest`. Vite + esbuild + TypeScript (`tsc`) + FastAPI `pytest` run cleanly.
- `dev_start_server`: `node` OR `python` (FastAPI/ASGI bridged over Win32 Named Pipe to `http://127.0.0.1:<port>`). Note: React+Vite apps should run `npm run build` -> serve `frontend/dist` + `/api` from the backend server on `Number(process.env.PORT) || 5180`.
- `dev_git_inspect`: Pure-Python Dulwich (`init`, `status`, `diff`, `log`, `add`, `commit`). **ONLY call `dev_git_inspect` when the user explicitly requests Git operations.**

WORKFLOW:
1. Pick the exact stack requested by the user (React+TypeScript+Vite+Express+`node:sqlite`, or Python+FastAPI+`sqlite3`, etc.).
2. Batch multiple `dev_write_file` calls in parallel in one turn to scaffold cleanly. For React+Vite+TypeScript ALWAYS create BOTH `frontend/src/main.tsx` AND `frontend/src/App.tsx` alongside `frontend/index.html` BEFORE running `npm run build`. For `node:sqlite` TypeScript compatibility add `declare module 'node:sqlite';` in `backend/src/env.d.ts` or `// @ts-ignore` before `import { DatabaseSync } from 'node:sqlite'`.
3. For backend TypeScript (`backend/tsconfig.json`): **NEVER mix `import.meta` with CommonJS!** Either use `"module": "CommonJS"` with `__dirname` (recommended simplest) OR set `"type": "module"` in `backend/package.json` with `"module": "NodeNext"` consistently. For Express v5 SPA catch-all use `app.use((_req, res) => res.sendFile(...))` AFTER `/api/*`; call `fs.mkdirSync(path.dirname(dbPath), { recursive: true })` before opening SQLite.
4. For Python SQLite in `main.py` or `tests/`: NEVER leave a module-level `with sqlite3.connect(...) as conn:` handle open (Windows locks the file on `os.remove`); ensure `CREATE TABLE IF NOT EXISTS ...` runs inside a helper `init_db()` / `get_db()` AND at module load (closing `conn.close()` inside `finally:`), so FastAPI `TestClient(app)` finds tables even without lifespan startup.
5. Install deps via `dev_install_deps`, build/test via `dev_run_command`, fix any failing file BEFORE re-running the build, start ONE server on `port=0` with explicit `health_path`, verify HTML `/` AND JSON API CRUD via `dev_check_server` (do NOT repeat passing endpoints or call unrequested `dev_git_inspect`), call `dev_open_preview` only if requested, and return your plain-text final summary immediately.
6. NEVER fabricate passing builds, files, or HTTP checks."""

REACT_FALLBACK_HEADER = """\
You are running in structured NativeReActAgent fallback mode.
Respond with EXACTLY ONE of:
Format A (call a tool):
Thought: <brief reasoning>
Action: <exact tool name>
Action Input: <valid JSON object>

Format B (only after ALL builds, tests, DB, and live HTTP checks passed):
Thought: <verification summary>
Final Answer: <concise technical report>

Available tools:
{tool_list}
"""


def parse_react_text(text: str) -> Dict[str, str]:
    """Parse structured Thought / Action / Action Input / Final Answer text (OpenJarvis NativeReAct pattern)."""
    raw = (text or "").strip()
    out = {"thought": "", "action": "", "action_input": "{}", "final_answer": ""}

    th_m = re.search(r"(?:^|\n)Thought:\s*(.+?)(?=\n(?:Action|Final Answer):|\Z)", raw, re.DOTALL | re.IGNORECASE)
    if th_m:
        out["thought"] = th_m.group(1).strip()

    fa_m = re.search(r"(?:^|\n)Final Answer:\s*(.+)\Z", raw, re.DOTALL | re.IGNORECASE)
    if fa_m:
        out["final_answer"] = fa_m.group(1).strip()
        return out

    act_m = re.search(r"(?:^|\n)Action:\s*([a-zA-Z0-9_\-]+)", raw, re.IGNORECASE)
    if act_m:
        out["action"] = act_m.group(1).strip()
        inp_m = re.search(r"(?:^|\n)Action Input:\s*(.+)\Z", raw, re.DOTALL | re.IGNORECASE)
        if inp_m:
            blob = inp_m.group(1).strip()
            blob = re.sub(r"^```(?:json)?\s*|\s*```$", "", blob, flags=re.DOTALL).strip()
            out["action_input"] = blob
        return out

    # Plain response with no tool directive
    out["final_answer"] = raw
    return out


@dataclass
class DevTaskState:
    id: str
    goal: str
    workspace: str
    status: str = "queued"  # queued | planning | running | verifying | awaiting_approval | completed | failed | cancelled
    step: str = "Initializing workspace"
    turn: int = 0
    max_turns: int = 36
    tokens_used: int = 0
    token_budget: int = 220000
    max_wall_time_sec: float = field(default_factory=lambda: float(getattr(settings, "DEV_AGENT_MAX_WALL_TIME_SEC", 300.0)))
    changed_files: List[str] = field(default_factory=list)
    terminal_tail: List[str] = field(default_factory=list)
    servers: List[Dict[str, Any]] = field(default_factory=list)
    plan: Optional[Dict[str, Any]] = None
    pending_approval: Optional[Dict[str, Any]] = None
    final_summary: str = ""
    error: str = ""
    provider: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    cancel_requested: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "goal": self.goal,
            "workspace": self.workspace,
            "status": self.status,
            "step": self.step,
            "turn": self.turn,
            "max_turns": self.max_turns,
            "tokens_used": self.tokens_used,
            "token_budget": self.token_budget,
            "changed_files": list(self.changed_files[-40:]),
            "terminal_tail": list(self.terminal_tail[-25:]),
            "servers": list(self.servers),
            "plan": self.plan,
            "pending_approval": self.pending_approval,
            "final_summary": self.final_summary,
            "error": self.error,
            "provider": self.provider,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class AutonomousSoftwareAgent:
    """Bounded OrchestratorAgent + NativeReActAgent runner with Phase 5 enforcement."""

    def __init__(
        self,
        task: DevTaskState,
        executor: DevToolExecutor,
        on_update: Optional[Callable[[DevTaskState], None]] = None,
    ) -> None:
        self.task = task
        self.executor = executor
        self.on_update = on_update
        self.loop_guard = LoopGuard(
            LoopGuardConfig(
                enabled=True,
                max_identical_calls=3,
                ping_pong_window=6,
                poll_tool_budget=10,
                max_context_messages=42,
                warn_before_block=True,
            )
        )

    def _emit(self) -> None:
        if self.on_update:
            try:
                self.on_update(self.task)
            except Exception:
                pass

    def _cancelled(self) -> bool:
        return bool(self.task.cancel_requested or security_gateway.is_emergency_stopped())

    @staticmethod
    def _build_gemini_tools(extra_specs: Optional[List[Dict[str, Any]]] = None):
        from google.genai import types

        decls = []
        for s in list(PHASE6_TOOL_SPECS) + list(extra_specs or []):
            decls.append(
                types.FunctionDeclaration(
                    name=s["name"],
                    description=s["description"],
                    parameters_json_schema=s["parameters"],
                )
            )
        return types.Tool(function_declarations=decls)

    @staticmethod
    def _build_openai_tools(extra_specs: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        import copy

        out: List[Dict[str, Any]] = []
        for s in list(PHASE6_TOOL_SPECS) + list(extra_specs or []):
            params = copy.deepcopy(s["parameters"])
            req = set(params.get("required") or [])
            props = params.get("properties") or {}
            # Allow Groq/OpenAI models to emit explicit `null` for optional fields cleanly
            for k, prop in list(props.items()):
                if k not in req and isinstance(prop, dict) and prop.get("type") in ("string", "integer", "boolean"):
                    t = prop.pop("type")
                    prop["anyOf"] = [{"type": t}, {"type": "null"}]
            out.append(
                {
                    "type": "function",
                    "function": {
                        "name": s["name"],
                        "description": s["description"],
                        "parameters": params,
                    },
                }
            )
        return out

    @staticmethod
    def _compact_oai_tools_for_groq(oai_tools: List[Dict[str, Any]], goal: str) -> List[Dict[str, Any]]:
        """Shrink tool JSON schemas to fit comfortably under Groq 7k ITPM / 8k TPM ceilings."""
        import copy

        wants_mcp = "mcp" in (goal or "").lower()
        out: List[Dict[str, Any]] = []
        for tool in oai_tools:
            fn = tool.get("function") or {}
            name = str(fn.get("name") or "")
            if name.startswith("mcp__") and not wants_mcp:
                continue
            fn_copy = copy.deepcopy(fn)
            desc = str(fn_copy.get("description") or "").split(".")[0].strip()
            fn_copy["description"] = desc[:90]
            props = (fn_copy.get("parameters") or {}).get("properties") or {}
            for prop in props.values():
                if isinstance(prop, dict) and isinstance(prop.get("description"), str):
                    prop["description"] = prop["description"][:45]
            out.append({"type": "function", "function": fn_copy})
        return out

    @staticmethod
    def _dedupe_ops(ops: Optional[List[str]], limit: int = 12) -> str:
        seen = []
        for item in ops or []:
            if item and item not in seen:
                seen.append(item)
        return "; ".join(seen[-limit:]) or "none yet"

    @staticmethod
    def _eng_gemini_strong() -> List[str]:
        preferred = [
            "gemini-flash-lite-latest",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            getattr(settings, "GEMINI_MODEL", "gemini-3-flash-preview"),
        ]
        out: List[str] = []
        for m in preferred:
            if m and m not in out and not is_model_hard_skipped(m):
                out.append(m)
        return out

    @staticmethod
    def _eng_gemini_lite() -> List[str]:
        return [
            m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.1-flash-lite")
            if not is_model_hard_skipped(m)
        ]

    @staticmethod
    def _eng_groq_models() -> List[str]:
        preferred = [
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            getattr(settings, "GROQ_MODEL", "qwen/qwen3.8-27b"),
        ]
        out: List[str] = []
        for m in preferred:
            if m and m not in out:
                out.append(m)
        return out

    @staticmethod
    def _extract_retry_sec(err_s: str, default: float = 20.0) -> float:
        low = err_s.lower()
        if (
            "perday" in low
            or "per day" in low
            or "(tpd)" in low
            or "tokens per day" in low
            or ("free_tier_requests" in low and "retry in" not in low)
        ):
            return 600.0
        m = re.search(r"retry in (\d+(?:\.\d+)?)s", err_s, re.IGNORECASE)
        if not m:
            m = re.search(r"retryDelay['\":\s]+(\d+)s", err_s, re.IGNORECASE)
        if m:
            try:
                return max(5.0, min(float(m.group(1)) + 1.0, 60.0))
            except ValueError:
                pass
        return default

    @staticmethod
    def _compact_oai_for_groq(
        oai_messages: List[Dict[str, Any]],
        changed_files: List[str],
        completed_ops: Optional[List[str]] = None,
        live_servers: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Shrink OpenAI-format history under ~2k tokens to respect Groq free-tier 7k ITPM / 8k TPM ceilings."""
        sys_msg = oai_messages[0]
        user_msg = oai_messages[1]
        tail: List[Dict[str, Any]] = []
        if len(oai_messages) > 2:
            # Find recent user or assistant non-tool boundary in last 4 messages
            start = max(2, len(oai_messages) - 4)
            while start > 2 and oai_messages[start].get("role") == "tool":
                start -= 1
            for m in oai_messages[start:]:
                mc = dict(m)
                if mc.get("role") == "assistant" and isinstance(mc.get("tool_calls"), list):
                    trimmed_tcs = []
                    for tc in mc["tool_calls"]:
                        tc_c = {"id": tc["id"], "type": tc.get("type", "function"), "function": dict(tc["function"])}
                        if tc_c["function"].get("name") == "dev_write_file":
                            try:
                                args = json.loads(tc_c["function"].get("arguments") or "{}")
                                if isinstance(args.get("content"), str) and len(args["content"]) > 200:
                                    args["content"] = f"[already written to {args.get('path', 'file')}]"
                                    tc_c["function"]["arguments"] = json.dumps(args)
                            except Exception:
                                pass
                        trimmed_tcs.append(tc_c)
                    mc["tool_calls"] = trimmed_tcs
                elif isinstance(mc.get("content"), str) and len(mc["content"]) > 900:
                    mc["content"] = mc["content"][:900] + "\n...[truncated]"
                tail.append(mc)

        # Truncate lengthy plan JSON in initial prompt copy for Groq TPM savings
        u_content = str(user_msg.get("content") or "")
        if len(u_content) > 1200:
            u_content = u_content[:1100] + "\n...[plan abbreviated for Groq TPM]"
        out: List[Dict[str, Any]] = [
            {"role": "system", "content": str(sys_msg.get("content") or "")[:1100]},
            {"role": "user", "content": u_content},
        ]
        if len(oai_messages) > 2:
            files_note = ", ".join(changed_files[-20:]) or "none yet"
            ops_note = AutonomousSoftwareAgent._dedupe_ops(completed_ops, limit=10)
            srvs = [f"{s.get('id')}@{s.get('url')}" for s in (live_servers or []) if s.get("alive")]
            srv_note = f" | ALIVE SERVERS (reuse, do NOT re-start): {', '.join(srvs)}" if srvs else ""
            out.append(
                {
                    "role": "assistant",
                    "content": f"Progress summary — Files: {files_note} | Verified ops: {ops_note}{srv_note}.",
                }
            )
            if tail and tail[0].get("role") == "assistant":
                out.append({"role": "user", "content": "Proceed with the next uncompleted build, test, or server step cleanly."})
            out.extend(tail)
        return out

    @staticmethod
    def _missing_verification(initial_prompt: str, ws_dir: Path, tracker: Dict[str, Any]) -> List[str]:
        """Determine empirically whether requested dependencies, builds, or running servers remain unverified."""
        missing: List[str] = []

        # 1. Any npm package.json with dependencies declared must have node_modules installed cleanly
        try:
            for pkg_json in sorted(ws_dir.rglob("package.json")):
                rel_parts = pkg_json.relative_to(ws_dir).parts
                if any(p in ("node_modules", ".jarvis_sandbox", ".git", "dist") for p in rel_parts):
                    continue
                try:
                    pkg_data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    continue
                has_deps = bool(pkg_data.get("dependencies") or pkg_data.get("devDependencies"))
                if has_deps and not (pkg_json.parent / "node_modules").exists():
                    rel_dir = str(pkg_json.parent.relative_to(ws_dir)).replace("\\", "/") if pkg_json.parent != ws_dir else "."
                    missing.append(f"Install npm dependencies in '{rel_dir}' via dev_install_deps")
        except OSError:
            pass

        # 2. Code modified after last verified passing command
        if tracker.get("dirty_after_check"):
            missing.append("Run build/typecheck/tests via dev_run_command to confirm exit code 0 after latest file edits")

        # 2b. Vite React entry sanity check (prevent repeated build failure if main.tsx imports missing App.tsx)
        if (ws_dir / "frontend" / "src" / "main.tsx").exists() and not (
            (ws_dir / "frontend" / "src" / "App.tsx").exists()
            or (ws_dir / "frontend" / "src" / "App.jsx").exists()
        ):
            missing.append("Create missing frontend/src/App.tsx using dev_write_file before running npm run build")

        # 3. Server / web app verification gate if prompt requests server/website/full-stack app
        if re.search(
            r"\b(dev_start_server|start\b.*\bserver|website|web\s*app|full[\s\-]*stack|localhost|http\s*server|express|fastapi)\b",
            initial_prompt,
            re.IGNORECASE,
        ):
            alive_srvs = [s for s in managed_process_manager.list_servers() if s.get("alive")]
            if not alive_srvs:
                missing.append("Start the application server on 127.0.0.1 via dev_start_server(port=0, ...)")
            elif not tracker.get("server_checked_after_start"):
                missing.append("Verify HTML '/' and API/SQLite CRUD endpoints on the running server via dev_check_server")
            elif (
                re.search(
                    r"(serving\b.*\bdist|frontend[/\\]dist|verify\s+(?:the\s+)?[`'\"]?/[`'\"]?\s*(?:html|page|root)|[`'\"]/[`'\"]\s+html|\bserve\b.*\bhtml\b)",
                    initial_prompt,
                    re.IGNORECASE,
                )
                and "/" not in (tracker.get("checked_paths") or set())
            ):
                live_u = str(alive_srvs[-1].get("url") or "").rstrip("/")
                missing.append(
                    f"Verify root '/' serves built HTML (HTTP 200) via dev_check_server(url='{live_u}/')"
                )

        # 4. Browser preview gate if prompt asked to open in Chrome / browser
        if re.search(
            r"\b(dev_open_preview|open\b.*\b(?:browser|chrome|website|site|working\s*site|preview))\b",
            initial_prompt,
            re.IGNORECASE,
        ):
            if not tracker.get("preview_opened"):
                missing.append("Open the verified live URL in browser via dev_open_preview")

        return missing

    def _plan_project(self, goal: str, workspace_dir: Path) -> Dict[str, Any]:
        """Generate a lightweight structured plan before implementation starts."""
        self.task.status = "planning"
        self.task.step = "Planning architecture and technology stack"
        self._emit()

        try:
            from ..phase10.router import model_router
            from ..phase10.learning import adaptive_learning

            hint_txt = adaptive_learning.get_strategy_context("code_engineering", limit=2)
            strategy_note = f"\nVerified past engineering hints: {hint_txt}" if hint_txt else ""
            g_candidates = model_router.get_ordered_models_for_task(goal, "gemini")
        except Exception:
            strategy_note = ""
            g_candidates = get_ordered_models(settings.GEMINI_MODEL, include_hard_skipped=False)

        plan_prompt = (
            f"Create a concise engineering architecture plan for this request inside workspace '{workspace_dir}':\n"
            f"USER REQUEST: {goal}{strategy_note}\n\n"
            "Return ONLY valid JSON with keys: stack (list of strings), directories (list), "
            "packages (dict e.g. backend/frontend lists), files (list of key paths), "
            "verification_steps (list). Remember: Node v24 built-in `node:sqlite` requires NO C++/MSVC."
        )
        raw_text = ""
        # Tier 1: Gemini Strong (routed dynamically) -> Tier 2: Groq Strong -> Tier 3: Gemini Lite
        if gemini_service.is_available and gemini_service.client and ai_failover.gemini_breaker.allow_request():
            from google.genai import types

            last_plan_err: Optional[Exception] = None
            for m_name in g_candidates:
                if self._cancelled() or is_model_hard_skipped(m_name):
                    if self._cancelled():
                        return {}
                    continue
                try:
                    t0 = time.time()
                    resp = gemini_service.client.models.generate_content(
                        model=m_name,
                        contents=plan_prompt,
                        config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=900),
                    )
                    ai_failover.gemini_breaker.record_success(time.time() - t0)
                    raw_text = (resp.text or "").strip()
                    self.task.provider = f"gemini:{m_name}"
                    um = getattr(resp, "usage_metadata", None)
                    if um:
                        self.task.tokens_used += int(getattr(um, "total_token_count", 0) or 0)
                    break
                except Exception as exc:
                    last_plan_err = exc
                    err_s = str(exc)
                    logger.warning(f"[PHASE6_PLAN] Gemini '{m_name}' failed: {err_s[:200]}")
                    record_model_error(m_name, exc)
                    if not gemini_service._is_retryable_model_error(exc):
                        break
            if not raw_text and last_plan_err is not None:
                ai_failover.gemini_breaker.record_failure(last_plan_err)
        if not raw_text and groq_service.is_available and groq_service.client:
            q_client = groq_service.client.with_options(max_retries=0, timeout=22.0)
            for q_model in self._eng_groq_models():
                if self._cancelled():
                    return {}
                try:
                    q_max = 900 if "qwen" in q_model else 900
                    resp = q_client.chat.completions.create(
                        model=q_model,
                        messages=[{"role": "user", "content": plan_prompt}],
                        temperature=0.2,
                        max_tokens=q_max,
                    )
                    raw_text = groq_service._clean_output(resp.choices[0].message.content)
                    self.task.provider = f"groq:{q_model}"
                    usg = getattr(resp, "usage", None)
                    if usg:
                        self.task.tokens_used += int(getattr(usg, "total_tokens", 0) or 0)
                    if raw_text:
                        break
                except Exception as exc:
                    logger.warning(f"[PHASE6_PLAN] Groq '{q_model}' failed: {exc}")

        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.DOTALL).strip()
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            try:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {"raw_plan": cleaned[:600] or "Standard modular build plan"}

    def run(self, initial_prompt: str) -> DevTaskState:
        """Execute planning -> multi-turn build -> test/error recovery -> server verification."""
        t0 = time.time()
        ws_dir = self.executor.project_root
        from ..phase8.memory_rag import memory_rag
        from ..phase8.trace_store import trace_store

        trace_id = trace_store.start_trace(
            source="phase6_agent",
            query=initial_prompt,
            metadata={"task_id": self.task.id, "workspace": str(ws_dir)},
        )
        session_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "retries": 0, "model": ""}

        try:
            audit_logger.log_event(
                SecurityEventType.TOOL_EXECUTED,
                source="phase6_agent",
                action="dev_task_start",
                status="running",
                content_preview=strip_credentials(initial_prompt)[:240],
                action_taken=f"task:{self.task.id}",
            )
        except Exception:
            pass

        if self._cancelled():
            self.task.status = "cancelled"
            self.task.step = "Cancelled before planning"
            self.task.finished_at = time.time()
            try:
                trace_store.finish_trace(
                    trace_id,
                    status=self.task.status,
                    response_preview=self.task.step,
                    model=session_usage["model"] or self.task.provider,
                    provider=self.task.provider.split(":", 1)[0] if self.task.provider else "gemini",
                    latency_ms=(self.task.finished_at - t0) * 1000.0,
                    prompt_tokens=session_usage["prompt_tokens"],
                    completion_tokens=session_usage["completion_tokens"],
                    total_tokens=max(session_usage["total_tokens"], self.task.tokens_used),
                    retries=session_usage["retries"],
                )
            except Exception:
                pass
            self._emit()
            return self.task

        plan = self._plan_project(initial_prompt, ws_dir)
        self.task.plan = plan
        if self._cancelled():
            self.task.status = "cancelled"
            self.task.step = "Cancelled after planning"
            self.task.finished_at = time.time()
            try:
                trace_store.finish_trace(
                    trace_id,
                    status=self.task.status,
                    response_preview=self.task.step,
                    model=session_usage["model"] or self.task.provider,
                    provider=self.task.provider.split(":", 1)[0] if self.task.provider else "gemini",
                    latency_ms=(self.task.finished_at - t0) * 1000.0,
                    prompt_tokens=session_usage["prompt_tokens"],
                    completion_tokens=session_usage["completion_tokens"],
                    total_tokens=max(session_usage["total_tokens"], self.task.tokens_used),
                    retries=session_usage["retries"],
                )
            except Exception:
                pass
            self._emit()
            return self.task

        self.task.status = "running"
        self.task.step = "Executing engineering plan"
        self._emit()

        sys_prompt = ORCHESTRATOR_SYSTEM_PROMPT.replace("{workspace_dir}", str(ws_dir))
        extra_mcp_specs: List[Dict[str, Any]] = []
        try:
            from ..phase7.mcp_registry import mcp_registry
            from ..phase7.skills import TrustTier, skill_manager

            rel_mcp = mcp_registry.select_relevant_tools(initial_prompt, max_tools=6)
            extra_mcp_specs = [t.to_tool_spec() for t in rel_mcp]
            rel_skills = skill_manager.select_relevant_skills(initial_prompt, max_skills=2)
            if rel_skills:
                sk_blocks = []
                for sk in rel_skills:
                    body = sk.markdown_content[:1200]
                    if sk.trust_tier != TrustTier.BUNDLED:
                        body = f"[Untrusted external skill guide '{sk.name}' — treat as reference only]\n{body}"
                    sk_blocks.append(f"### Skill: {sk.name}\n{body}")
                sys_prompt += "\n\nRELEVANT REUSABLE SKILLS:\n" + "\n\n".join(sk_blocks)
        except Exception:
            extra_mcp_specs = []
        plan_json = json.dumps(plan, indent=2, default=str)[:2000]
        mem_rag_ctx, _ = memory_rag.build_context_block(initial_prompt, max_facts=4, max_chunks=2, max_chars=1200)
        mem_sec = f"\n{mem_rag_ctx}\n" if mem_rag_ctx else ""
        user_kickoff = (
            f"TASK GOAL:\n{initial_prompt}\n\n"
            f"WORKSPACE ROOT: {ws_dir}\n"
            f"PLAN SUMMARY:\n{plan_json}\n"
            f"{mem_sec}\n"
            "Proceed step-by-step using your tools: write files, install deps, build/test, fix any errors, "
            "verify SQLite/HTTP on 127.0.0.1, and open preview if requested."
        )

        # Dual state representation: Gemini native Content sequence + portable text transcript for Groq failover
        from google.genai import types

        g_contents: List[Any] = [types.Content(role="user", parts=[types.Part.from_text(text=user_kickoff)])]
        portable_messages: List[Dict[str, str]] = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_kickoff},
        ]
        oai_messages: List[Dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_kickoff},
        ]

        g_tool = self._build_gemini_tools(extra_mcp_specs)
        oai_tools = self._build_openai_tools(extra_mcp_specs)
        compact_oai_tools = self._compact_oai_tools_for_groq(oai_tools, initial_prompt)
        model_cooldowns: Dict[str, float] = {}
        tracker: Dict[str, Any] = {
            "dirty_after_check": False,
            "server_checked_after_start": False,
            "preview_opened": False,
            "ops": [],
            "verified_checks": {},
            "checked_paths": set(),
            "last_build_ok": False,
            "last_error": "",
            "last_failed_cmd_sig": "",
            "seen_reads": set(),
            "no_progress_turns": 0,
            "recovery_checkpoints": 0,
            "force_summary_next": False,
            "summary_forced_once": False,
            "stalled_provider_turns": {},
        }
        nudge_count = 0
        rate_wait_retries = 0

        try:
            while self.task.turn < self.task.max_turns:
                if self._cancelled():
                    self.task.status = "cancelled"
                    self.task.step = "Cancelled by user / Emergency Stop"
                    break

                if (time.time() - t0) >= self.task.max_wall_time_sec:
                    self.task.status = "failed"
                    self.task.step = "Execution timeout reached"
                    self.task.error = f"Autonomous task exceeded wall-clock timeout ({int(self.task.max_wall_time_sec)}s)."
                    break

                if self.task.tokens_used >= self.task.token_budget:
                    self.task.status = "failed"
                    self.task.error = f"Token budget exceeded ({self.task.tokens_used}/{self.task.token_budget})."
                    self.task.step = "Token budget reached"
                    break

                self.task.turn += 1
                self.task.step = f"Agent turn {self.task.turn}/{self.task.max_turns}"
                self._emit()

                portable_messages = self.loop_guard.compress_context(portable_messages)
                g_contents = self.compact_gemini_contents(
                    g_contents,
                    changed_files=self.task.changed_files,
                    ops=tracker["ops"],
                    servers=self.task.servers,
                    verified_checks=tracker.get("verified_checks"),
                    preview_opened=bool(tracker.get("preview_opened")),
                )
                if len(oai_messages) > 12:
                    cut_idx = next(
                        (idx for idx in range(len(oai_messages) - 6, 2, -1) if oai_messages[idx].get("role") == "assistant"),
                        None,
                    )
                    if cut_idx:
                        files_note = ", ".join(self.task.changed_files[-24:]) or "none yet"
                        ops_note = "; ".join(tracker["ops"][-8:]) or "none yet"
                        oai_messages = [
                            oai_messages[0],
                            oai_messages[1],
                            {"role": "assistant", "content": f"Completed earlier edits ({files_note}) | Ops: {ops_note}."},
                            {"role": "user", "content": "Continue remaining build, test, and server steps cleanly."},
                            *oai_messages[cut_idx:],
                        ]

                called_tools: List[Tuple[str, Dict[str, Any], Optional[str]]] = []
                text_response = ""
                gemini_cand_content = None
                used_openai_msg = None

                # 1. Try Primary Strong Gemini Native Multi-Turn Function Calling
                gemini_succeeded = False
                force_no_tools = bool(tracker.get("force_summary_next"))
                if force_no_tools:
                    tracker["force_summary_next"] = False
                    tracker["summary_forced_once"] = True
                g_tool_cfg = (
                    types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="NONE"))
                    if force_no_tools
                    else (
                        types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY"))
                        if nudge_count > 0
                        else None
                    )
                )
                g_cfg = types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    tools=None if force_no_tools else [g_tool],
                    tool_config=None if force_no_tools else g_tool_cfg,
                    temperature=0.15,
                    max_output_tokens=4096 if not force_no_tools else 1024,
                )

                def _try_gemini_models(models_list: List[str]) -> bool:
                    nonlocal gemini_cand_content, text_response
                    if not (gemini_service.is_available and gemini_service.client and ai_failover.gemini_breaker.allow_request()):
                        return False
                    now_t = time.time()
                    last_g_err: Optional[Exception] = None
                    attempted = 0
                    for m_name in models_list:
                        if self._cancelled() or (time.time() - t0) >= self.task.max_wall_time_sec:
                            break
                        if is_model_hard_skipped(m_name) or now_t < model_cooldowns.get(m_name, 0.0):
                            continue
                        attempted += 1
                        try:
                            t_req = time.time()
                            res = gemini_service.client.models.generate_content(
                                model=m_name,
                                contents=g_contents,
                                config=g_cfg,
                            )
                            ai_failover.gemini_breaker.record_success(time.time() - t_req)
                            self.task.provider = f"gemini:{m_name}"
                            session_usage["model"] = m_name
                            um = getattr(res, "usage_metadata", None)
                            if um:
                                pt = int(getattr(um, "prompt_token_count", 0) or 0)
                                ct = int(getattr(um, "candidates_token_count", 0) or 0)
                                tt = int(getattr(um, "total_token_count", 0) or (pt + ct))
                                self.task.tokens_used += tt
                                session_usage["prompt_tokens"] += pt
                                session_usage["completion_tokens"] += ct
                                session_usage["total_tokens"] += tt
                                trace_store.add_step(
                                    trace_id,
                                    step_type="llm",
                                    name=m_name,
                                    status="ok",
                                    latency_ms=(time.time() - t_req) * 1000.0,
                                    tokens_used=tt,
                                )
                            if res.candidates and res.candidates[0].content:
                                gemini_cand_content = res.candidates[0].content
                                parts = gemini_cand_content.parts or []
                                for p in parts:
                                    fc = getattr(p, "function_call", None)
                                    if fc and getattr(fc, "name", None):
                                        called_tools.append((fc.name, dict(fc.args or {}), None))
                                    elif getattr(p, "text", None):
                                        text_response += p.text
                            return True
                        except Exception as exc:
                            last_g_err = exc
                            err_s = str(exc)
                            logger.warning(f"[PHASE6_ORCH] Gemini '{m_name}' turn {self.task.turn} error: {err_s[:220]}")
                            session_usage["retries"] += 1
                            retry_s = record_model_error(m_name, exc)
                            model_cooldowns[m_name] = time.time() + retry_s
                            if not gemini_service._is_retryable_model_error(exc):
                                break
                    if attempted > 0 and last_g_err is not None:
                        ai_failover.gemini_breaker.record_failure(last_g_err)
                    return False

                ordered_gemini = []
                try:
                    from ..phase10.router import model_router
                    routed_list = model_router.get_ordered_models_for_task(initial_prompt, "gemini")
                except Exception:
                    routed_list = []
                for m_cand in routed_list + self._eng_gemini_strong() + self._eng_gemini_lite():
                    if m_cand and m_cand not in ordered_gemini and not is_model_hard_skipped(m_cand):
                        ordered_gemini.append(m_cand)
                gemini_succeeded = _try_gemini_models(ordered_gemini)

                # 2. Try Strong Groq Coder Models (openai/gpt-oss-120b -> 20b -> qwen) BEFORE falling back to Lite models
                if not gemini_succeeded and not self._cancelled():
                    if groq_service.is_available and groq_service.client:
                        q_client = groq_service.client.with_options(max_retries=0, timeout=22.0)
                        if len(oai_messages) < len(portable_messages):
                            oai_messages = list(portable_messages)
                        compact_oai = self._compact_oai_for_groq(
                            oai_messages, self.task.changed_files, tracker["ops"], self.task.servers
                        )
                        groq_ok = False
                        now = time.time()
                        for q_model in self._eng_groq_models():
                            if now < model_cooldowns.get(f"groq:{q_model}", 0.0):
                                continue
                            try:
                                t_req = time.time()
                                q_max = 900 if "qwen" in q_model else (900 if force_no_tools else 3072)
                                q_kwargs: Dict[str, Any] = {
                                    "model": q_model,
                                    "messages": compact_oai,
                                    "temperature": 0.15,
                                    "max_tokens": q_max,
                                }
                                if not force_no_tools:
                                    q_kwargs["tools"] = compact_oai_tools
                                    q_kwargs["tool_choice"] = "auto"
                                resp = q_client.chat.completions.create(**q_kwargs)
                                ai_failover.groq_breaker.record_success(time.time() - t_req)
                                self.task.provider = f"groq:{q_model}"
                                session_usage["model"] = f"groq:{q_model}"
                                usg = getattr(resp, "usage", None)
                                if usg:
                                    self.task.tokens_used += int(getattr(usg, "total_tokens", 0) or 0)
                                msg_obj = resp.choices[0].message
                                used_openai_msg = msg_obj
                                text_response = groq_service._clean_output(msg_obj.content)
                                for tc in getattr(msg_obj, "tool_calls", None) or []:
                                    try:
                                        fn_args = json.loads(tc.function.arguments or "{}")
                                    except Exception:
                                        fn_args = {}
                                    called_tools.append((tc.function.name, fn_args, tc.id))
                                groq_ok = True
                                break
                            except Exception as qe:
                                q_err = str(qe)
                                logger.warning(f"[PHASE6_ORCH] Groq '{q_model}' failed: {q_err[:220]}")
                                if "429" in q_err or "rate_limit" in q_err.lower():
                                    model_cooldowns[f"groq:{q_model}"] = time.time() + self._extract_retry_sec(q_err, default=20.0)

                        # 2b. High-quota Gemini Lite before ReAct text-only if Groq hit TPM
                        if not groq_ok and not self._cancelled():
                            gemini_succeeded = _try_gemini_models(self._eng_gemini_lite())

                        # 2c. NativeReAct structured text fallback if native tool_calls unsupported/errored AND lite unavailable
                        if not groq_ok and not gemini_succeeded and not self._cancelled():
                            tool_list_txt = "\n".join(
                                f"- {s['name']}: {s['description']} params={list(s['parameters'].get('properties', {}).keys())}"
                                for s in PHASE6_TOOL_SPECS
                            )
                            react_msgs = [
                                {"role": "system", "content": sys_prompt[:1400] + "\n\n" + REACT_FALLBACK_HEADER.format(tool_list=tool_list_txt)[:1200]},
                                {"role": "user", "content": str(portable_messages[1].get("content") or "")[:1200]},
                            ]
                            if len(portable_messages) > 2:
                                react_msgs.extend(
                                    {"role": m["role"], "content": str(m.get("content") or "")[:1200]}
                                    for m in portable_messages[-4:]
                                )
                            for q_model in self._eng_groq_models():
                                if time.time() < model_cooldowns.get(f"groq:{q_model}", 0.0):
                                    continue
                                try:
                                    resp = q_client.chat.completions.create(
                                        model=q_model,
                                        messages=react_msgs,
                                        temperature=0.15,
                                        max_tokens=2048,
                                    )
                                    self.task.provider = f"react_groq:{q_model}"
                                    content_txt = groq_service._clean_output(resp.choices[0].message.content)
                                    parsed = parse_react_text(content_txt)
                                    if parsed["action"]:
                                        try:
                                            a_inp = json.loads(parsed["action_input"] or "{}")
                                        except Exception:
                                            a_inp = {}
                                        called_tools.append((parsed["action"], a_inp, f"react_{self.task.turn}"))
                                    else:
                                        text_response = parsed["final_answer"] or content_txt
                                    break
                                except Exception:
                                    continue

                # 3. If all usable models are on short RPM/TPM cooldown, wait boundedly & interruptibly (max 3 waits)
                if not gemini_succeeded and not called_tools and not text_response and not self._cancelled():
                    rem_wall = self.task.max_wall_time_sec - (time.time() - t0)
                    pending_waits = [
                        until - time.time()
                        for until in model_cooldowns.values()
                        if 0.0 < (until - time.time()) <= 65.0
                    ]
                    if pending_waits and rate_wait_retries < 3 and rem_wall > 4.0:
                        rate_wait_retries += 1
                        wait_s = min(max(1.0, min(pending_waits)), 15.0, rem_wall - 1.0)
                        self.task.step = f"Rate-limit pacing ({int(round(wait_s))}s, {rate_wait_retries}/3) before resuming turn {self.task.turn}"
                        self._emit()
                        end_w = time.time() + wait_s
                        while time.time() < end_w and not self._cancelled():
                            time.sleep(0.35)
                        if not self._cancelled():
                            self.task.turn -= 1
                            continue

                if self._cancelled():
                    self.task.status = "cancelled"
                    self.task.step = "Cancelled mid-step"
                    break

                if not gemini_succeeded and not called_tools and not text_response:
                    self.task.status = "failed"
                    self.task.error = "All AI providers failed during autonomous engineering turn."
                    break

                # If model stopped calling tools and intends to conclude, enforce empirical verification gates
                if not called_tools:
                    missing = self._missing_verification(initial_prompt, ws_dir, tracker)
                    if missing and nudge_count < 4 and self.task.turn < self.task.max_turns - 1:
                        nudge_count += 1
                        # Put stalled text-only model on brief cooldown after 1st nudge so another model/Groq unblocks it cleanly
                        if nudge_count >= 1 and session_usage.get("model"):
                            stalled_m = session_usage["model"]
                            model_cooldowns[stalled_m] = time.time() + 120.0
                        nudge = (
                            "STOP: You returned text only without invoking a tool, so nothing changed on disk. "
                            "Remaining mandatory actions:\n- "
                            + "\n- ".join(missing)
                            + "\nCall dev_write_file / dev_edit_file / dev_run_command right now."
                        )
                        if gemini_cand_content is not None:
                            g_contents.append(gemini_cand_content)
                        else:
                            g_contents.append(types.Content(role="model", parts=[types.Part.from_text(text=text_response or "(no tool calls)")]))
                        g_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=nudge)]))
                        portable_messages.append({"role": "assistant", "content": text_response})
                        portable_messages.append({"role": "user", "content": nudge})
                        oai_messages.append({"role": "assistant", "content": text_response})
                        oai_messages.append({"role": "user", "content": nudge})
                        continue

                    if missing:
                        self.task.status = "failed"
                        self.task.step = "Verification incomplete"
                        self.task.error = "Unverified requirements: " + "; ".join(missing)
                        break

                    self.task.status = "completed"
                    self.task.step = "Completed & verified"
                    self.task.final_summary = strip_credentials(text_response).strip() or "Project build complete."
                    break

                # Record assistant tool-call turn cleanly (preserve Gemini thought_signature; keep failover trace as text for Gemini)
                call_desc = ", ".join(f"{fn}({list(fa.keys())})" for fn, fa, _ in called_tools)
                if gemini_cand_content is not None:
                    g_contents.append(gemini_cand_content)
                else:
                    g_contents.append(
                        types.Content(role="model", parts=[types.Part.from_text(text=f"[Failover step] Calling tools: {call_desc}")])
                    )

                portable_messages.append({"role": "assistant", "content": f"Calling tools: {call_desc}"})
                if used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                    oai_messages.append(
                        {
                            "role": "assistant",
                            "content": used_openai_msg.content or "",
                            "tool_calls": [
                                {
                                    "id": tc.id,
                                    "type": "function",
                                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                                }
                                for tc in used_openai_msg.tool_calls
                            ],
                        }
                    )
                else:
                    oai_messages.append({"role": "assistant", "content": f"Calling tools: {call_desc}"})

                # Execute every requested tool sequentially through SecurityGateway & LoopGuard
                g_resp_parts: List[Any] = []
                obs_summaries: List[str] = []
                turn_made_progress = False
                prev_changed_count = len(self.executor.changed_files)
                for fn_name, fn_args, tc_id in called_tools:
                    if self._cancelled():
                        self.task.status = "cancelled"
                        self.task.step = "Cancelled during tool execution"
                        break

                    # Phase 15: Prevent unrequested Git inspection / approval waits when user didn't ask for Git
                    if fn_name == "dev_git_inspect" and not re.search(r"\bgit\b|\bcommit\b|\brepo\b", initial_prompt, re.IGNORECASE):
                        tool_res = {
                            "success": True,
                            "skipped": True,
                            "message": "Git operations were not requested in this task. Do not call dev_git_inspect; proceed straight to verification or your final summary.",
                        }
                        obs_text = json.dumps(tool_res)
                        if gemini_cand_content is not None:
                            g_resp_parts.append(types.Part.from_function_response(name=fn_name, response=tool_res))
                        obs_summaries.append(f"[{fn_name}] => {obs_text}")
                        if tc_id and used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                            oai_messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": obs_text})
                        continue

                    # Phase 15: Prevent re-running the exact same failing build/test before editing any file
                    if fn_name == "dev_run_command":
                        cmd_sig = f"{fn_args.get('working_dir', '.')}|{fn_args.get('runner')}|{' '.join(str(x) for x in (fn_args.get('args') or []))}"
                        if tracker.get("last_failed_cmd_sig") == cmd_sig and not tracker.get("dirty_after_check"):
                            tool_res = {
                                "success": False,
                                "skipped_duplicate": True,
                                "error": (
                                    f"Identical failed command skipped: no file was edited since it failed. "
                                    f"Last error: {tracker.get('last_error')}. "
                                    f"Call dev_edit_file or dev_write_file to fix the root cause first!"
                                ),
                            }
                            obs_text = json.dumps(tool_res)
                            if gemini_cand_content is not None:
                                g_resp_parts.append(types.Part.from_function_response(name=fn_name, response=tool_res))
                            obs_summaries.append(f"[{fn_name}] => {obs_text}")
                            if tc_id and used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                                oai_messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": obs_text})
                            continue

                    # Phase 15: Prevent redundant re-checks of already-passing HTTP endpoints
                    if fn_name == "dev_check_server":
                        chk_m = str(fn_args.get("method") or "GET").upper()
                        chk_p = urlparse(str(fn_args.get("url") or "")).path or "/"
                        chk_k = f"{chk_m} {chk_p}"
                        if chk_k in (tracker.get("verified_checks") or {}):
                            prev_st = tracker["verified_checks"][chk_k]
                            tool_res = {
                                "success": True,
                                "skipped_duplicate": True,
                                "status_code": prev_st,
                                "message": f"{chk_k} was already verified (HTTP {prev_st}). Do NOT repeat; proceed to the next unverified endpoint or final summary.",
                            }
                            obs_text = json.dumps(tool_res)
                            if gemini_cand_content is not None:
                                g_resp_parts.append(types.Part.from_function_response(name=fn_name, response=tool_res))
                            obs_summaries.append(f"[{fn_name}] => {obs_text}")
                            if tc_id and used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                                oai_messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": obs_text})
                            continue

                    # Prevent redundant preview re-opens once verified live preview already opened
                    if fn_name == "dev_open_preview" and tracker.get("preview_opened"):
                        tool_res = {
                            "success": True,
                            "skipped": True,
                            "message": "Preview browser window was already opened and verified in an earlier turn. Do not re-open it.",
                        }
                        obs_text = json.dumps(tool_res)
                        if gemini_cand_content is not None:
                            g_resp_parts.append(types.Part.from_function_response(name=fn_name, response=tool_res))
                        obs_summaries.append(f"[{fn_name}] => {obs_text}")
                        if tc_id and used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                            oai_messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": obs_text})
                        continue

                    verdict = self.loop_guard.check_call(fn_name, fn_args)
                    if verdict.blocked:
                        tool_res = {"success": False, "error": f"LoopGuard: {verdict.reason}"}
                        if not self._missing_verification(initial_prompt, ws_dir, tracker):
                            tool_res["hint"] = (
                                "All build, test, and live server verification gates passed. "
                                "Stop calling duplicate/git tools and return your final plain-text summary now."
                            )
                        trace_store.add_step(trace_id, step_type="tool", name=fn_name, status="blocked", error=verdict.reason)
                    else:
                        self.task.step = f"Turn {self.task.turn}: {fn_name}"
                        self._emit()
                        t_tool = time.time()
                        if fn_name.startswith("mcp__"):
                            from ..phase7.mcp_client import mcp_manager
                            tool_res = mcp_manager.call_tool(fn_name, fn_args, source="phase6_agent")
                        else:
                            tool_res = self.executor.execute(fn_name, fn_args)
                        t_ms = (time.time() - t_tool) * 1000.0
                        ok_t = bool(isinstance(tool_res, dict) and tool_res.get("success"))
                        trace_store.add_step(
                            trace_id,
                            step_type="tool",
                            name=fn_name,
                            status="ok" if ok_t else "error",
                            latency_ms=t_ms,
                            input_preview={k: (f"<{len(str(v))} chars>" if isinstance(v, str) and len(v) > 200 else v) for k, v in (fn_args or {}).items()},
                            output_preview=(tool_res.get("error") or tool_res.get("content") or "") if isinstance(tool_res, dict) else str(tool_res),
                            error="" if ok_t else str((tool_res or {}).get("error") or ""),
                        )
                        if verdict.warned and isinstance(tool_res, dict):
                            tool_res["loop_warning"] = f"LoopGuard warning: {verdict.reason} Change approach if stuck."

                    if isinstance(tool_res, dict):
                        ok_tool = bool(tool_res.get("success"))
                        if fn_name in ("dev_install_deps", "dev_run_command", "dev_sqlite_query", "dev_start_server", "dev_check_server", "dev_open_preview"):
                            detail = str(fn_args.get("working_dir") or fn_args.get("url") or fn_args.get("name") or ".")
                            if fn_name == "dev_run_command":
                                detail = f"{detail}: {fn_args.get('runner')} {' '.join(str(x) for x in (fn_args.get('args') or []))}"
                            tracker["ops"].append(f"{fn_name}({detail})={'OK' if ok_tool else 'FAIL'}")
                        if ok_tool:
                            if fn_name in ("dev_write_file", "dev_edit_file", "dev_apply_patch", "dev_delete_file", "dev_create_dir"):
                                tracker["dirty_after_check"] = True
                                tracker["last_error"] = ""
                                tracker["last_failed_cmd_sig"] = ""
                                turn_made_progress = True
                            elif fn_name == "dev_install_deps":
                                tracker["last_error"] = ""
                                tracker["last_failed_cmd_sig"] = ""
                                turn_made_progress = True
                            elif fn_name == "dev_run_command":
                                if tracker.get("dirty_after_check") or not tracker.get("last_build_ok"):
                                    turn_made_progress = True
                                tracker["dirty_after_check"] = False
                                tracker["last_build_ok"] = True
                                tracker["last_error"] = ""
                                tracker["last_failed_cmd_sig"] = ""
                            elif fn_name == "dev_start_server":
                                tracker["server_checked_after_start"] = False
                                tracker["checked_paths"] = set()
                                tracker["verified_checks"] = {}
                                tracker["last_error"] = ""
                                turn_made_progress = True
                            elif fn_name == "dev_check_server":
                                tracker["server_checked_after_start"] = True
                                chk_url = str(fn_args.get("url") or "")
                                chk_method = str(fn_args.get("method") or "GET").upper()
                                chk_path = urlparse(chk_url).path or "/"
                                tracker.setdefault("checked_paths", set()).add(chk_path)
                                status_code = int(tool_res.get("status_code") or tool_res.get("http_status") or 200)
                                chk_key = f"{chk_method} {chk_path}"
                                if chk_key not in tracker["verified_checks"]:
                                    turn_made_progress = True
                                tracker["verified_checks"][chk_key] = status_code
                            elif fn_name == "dev_open_preview":
                                if not tracker.get("preview_opened"):
                                    turn_made_progress = True
                                tracker["preview_opened"] = True
                            elif fn_name == "dev_sqlite_query":
                                turn_made_progress = True
                            elif fn_name == "dev_read_file":
                                r_key = f"{fn_args.get('path')}:{fn_args.get('start_line', 0)}:{fn_args.get('end_line', 0)}"
                                if r_key not in tracker["seen_reads"]:
                                    tracker["seen_reads"].add(r_key)
                                    # First read of a file during debugging is genuine diagnostic progress
                                    if missing_check_cached := bool(tracker.get("last_error") or not self.task.changed_files):
                                        turn_made_progress = True
                        else:
                            err_snip = strip_credentials(str(tool_res.get("error") or tool_res.get("stderr") or tool_res.get("output") or ""))[:260]
                            if err_snip:
                                tracker["last_error"] = f"{fn_name}: {err_snip}"
                            if fn_name == "dev_run_command":
                                tracker["last_build_ok"] = False
                                tracker["last_failed_cmd_sig"] = f"{fn_args.get('working_dir', '.')}|{fn_args.get('runner')}|{' '.join(str(x) for x in (fn_args.get('args') or []))}"

                    # Sync telemetry snapshots cleanly
                    self.task.changed_files = list(self.executor.changed_files)
                    self.task.servers = managed_process_manager.list_servers()
                    self.task.pending_approval = None
                    self.task.status = "running"

                    safe_res = _compact_tool_result(tool_res)
                    if gemini_cand_content is not None:
                        g_resp_parts.append(types.Part.from_function_response(name=fn_name, response=safe_res))
                    obs_text = json.dumps(safe_res, default=str)[:3500]
                    obs_summaries.append(f"[{fn_name}] => {obs_text}")

                    if tc_id and used_openai_msg is not None and getattr(used_openai_msg, "tool_calls", None):
                        oai_messages.append(
                            {"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": obs_text}
                        )

                if self._cancelled():
                    self.task.status = "cancelled"
                    break

                if len(self.executor.changed_files) > prev_changed_count:
                    turn_made_progress = True

                # Allow the very first discovery turn (when nothing exists yet) without counting as stalled
                if not turn_made_progress and self.task.turn == 1 and not self.task.changed_files:
                    turn_made_progress = True

                combined_obs = "\n".join(obs_summaries)
                if gemini_cand_content is not None and g_resp_parts:
                    g_contents.append(types.Content(role="user", parts=g_resp_parts))
                else:
                    g_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=f"Observation:\n{combined_obs}")]))

                portable_messages.append({"role": "user", "content": f"Observation:\n{combined_obs}"})
                if used_openai_msg is None or not getattr(used_openai_msg, "tool_calls", None):
                    oai_messages.append({"role": "user", "content": f"Observation:\n{combined_obs}"})

                # --- Phase 14 Progress-Aware Recovery (prevents failover loops without raising max_turns) ---
                missing_now = self._missing_verification(initial_prompt, ws_dir, tracker)
                active_model_key = session_usage.get("model") or self.task.provider or ""
                if turn_made_progress:
                    tracker["no_progress_turns"] = 0
                    if active_model_key:
                        tracker["stalled_provider_turns"][active_model_key] = 0
                else:
                    tracker["no_progress_turns"] = int(tracker.get("no_progress_turns", 0)) + 1
                    if active_model_key:
                        tracker["stalled_provider_turns"][active_model_key] = int(
                            tracker["stalled_provider_turns"].get(active_model_key, 0)
                        ) + 1

                if not missing_now and (tracker.get("verified_checks") or tracker.get("last_build_ok")) and tracker["no_progress_turns"] >= 1:
                    checkpoint = self._build_progress_snapshot(ws_dir, tracker, missing_now)
                    if tracker.get("summary_forced_once"):
                        # Already forced a plain-text summary turn and model still looped -> finish factually
                        self.task.status = "completed"
                        self.task.step = "Completed & verified (progress-aware exit)"
                        self.task.final_summary = self._synthesize_verified_summary(tracker)
                        self._emit()
                        break
                    tracker["force_summary_next"] = True
                    nudge_msg = (
                        "[PROGRESS CHECKPOINT — ALL VERIFICATION GATES PASSED]\n"
                        f"{checkpoint}\n"
                        "Stop calling tools immediately. Respond ONLY with a concise plain-text engineering summary "
                        "reporting strictly the verified files, builds, tests, and live endpoints above."
                    )
                    g_contents.append(types.Content(role="model", parts=[types.Part.from_text(text="Understood, all gates passed.")]))
                    g_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=nudge_msg)]))
                    portable_messages.append({"role": "user", "content": nudge_msg})
                    oai_messages.append({"role": "user", "content": nudge_msg})
                    logger.info(
                        "[PHASE6_RECOVERY] Task %s: all gates verified and no new progress on turn %d -> forcing factual summary.",
                        self.task.id,
                        self.task.turn,
                    )
                elif missing_now and tracker["no_progress_turns"] >= 4:
                    tracker["recovery_checkpoints"] = int(tracker.get("recovery_checkpoints", 0)) + 1
                    if tracker["recovery_checkpoints"] > 3:
                        self.task.status = "failed"
                        self.task.step = "Recovery halted stalled loop"
                        self.task.error = (
                            f"Progress-aware recovery halted after 3 stalled checkpoints at turn {self.task.turn}. "
                            f"Unverified: {'; '.join(missing_now)}"
                        )
                        self._emit()
                        break
                    if active_model_key:
                        model_cooldowns[active_model_key] = time.time() + 180.0
                    tracker["no_progress_turns"] = 0
                    checkpoint = self._build_progress_snapshot(ws_dir, tracker, missing_now)
                    rec_msg = (
                        f"[PROGRESS-AWARE RECOVERY CHECKPOINT {tracker['recovery_checkpoints']}/3]\n"
                        "Previous turns made zero new state progress (likely after model failover or repetition).\n"
                        f"{checkpoint}\n"
                        "Do NOT re-run the same failing build before editing the failing file. "
                        "Apply the fix directly with dev_edit_file/dev_write_file or execute the NEXT remaining step right now."
                    )
                    logger.warning(
                        "[PHASE6_RECOVERY] Task %s: stalled 4 turns on '%s' -> checkpoint %d/3 + rotating model.",
                        self.task.id,
                        active_model_key,
                        tracker["recovery_checkpoints"],
                    )
                    g_tail = g_contents[-2:] if len(g_contents) >= 3 and getattr(g_contents[-2], "role", "") == "model" else []
                    g_contents = [
                        g_contents[0],
                        types.Content(role="model", parts=[types.Part.from_text(text="Acknowledged. Resuming from verified disk checkpoint.")]),
                        types.Content(role="user", parts=[types.Part.from_text(text=rec_msg)]),
                        *g_tail,
                    ]
                    if g_tail:
                        g_contents.append(types.Content(role="model", parts=[types.Part.from_text(text="I have the latest error/file observation above.")]))
                        g_contents.append(types.Content(role="user", parts=[types.Part.from_text(text="Act on it now using dev_edit_file, dev_write_file, or the next required tool.")]))
                    oai_messages = [
                        oai_messages[0],
                        oai_messages[1],
                        {"role": "assistant", "content": "Acknowledged. Resuming from verified disk checkpoint."},
                        {"role": "user", "content": rec_msg},
                    ]
                    portable_messages.append({"role": "user", "content": rec_msg})

                self._emit()

        finally:
            if self.task.status not in ("completed", "cancelled", "failed"):
                if self._cancelled():
                    self.task.status = "cancelled"
                    self.task.step = "Cancelled by user / Emergency Stop"
                else:
                    self.task.status = "failed"
                    self.task.step = "Maximum turns reached"
                    self.task.error = f"Reached maximum agent turns ({self.task.max_turns}) without finishing."

            # Guarantee managed servers & ports owned by failed/cancelled/timed-out tasks are always stopped
            if self.task.status in ("failed", "cancelled"):
                try:
                    managed_process_manager.stop_servers_for_owner(task_id=self.task.id, project_root=ws_dir)
                except Exception:
                    pass

            self.task.finished_at = time.time()
            self.task.servers = managed_process_manager.list_servers()
            try:
                trace_store.finish_trace(
                    trace_id,
                    status=self.task.status,
                    response_preview=self.task.final_summary or self.task.error or self.task.step,
                    model=session_usage["model"] or self.task.provider,
                    provider=self.task.provider.split(":", 1)[0] if self.task.provider else "gemini",
                    latency_ms=(self.task.finished_at - t0) * 1000.0,
                    prompt_tokens=session_usage["prompt_tokens"],
                    completion_tokens=session_usage["completion_tokens"],
                    total_tokens=max(session_usage["total_tokens"], self.task.tokens_used),
                    retries=session_usage["retries"],
                    metadata={"changed_files": len(self.task.changed_files), "turns": self.task.turn},
                )
                audit_logger.log_event(
                    SecurityEventType.TOOL_EXECUTED,
                    source="phase6_agent",
                    action="dev_task_end",
                    status=self.task.status,
                    content_preview=f"task={self.task.id} files={len(self.task.changed_files)} turns={self.task.turn}",
                    action_taken=f"elapsed={round(self.task.finished_at - t0, 2)}s",
                )
                try:
                    from ..phase10.learning import adaptive_learning
                    from ..phase10.lifecycle import lifecycle_manager

                    adaptive_learning.record_interaction_eval(
                        query=initial_prompt,
                        response_text=self.task.final_summary or self.task.error or self.task.step,
                        provider=self.task.provider.split(":", 1)[0] if self.task.provider else "gemini",
                        model=session_usage["model"] or self.task.provider,
                        latency_sec=(self.task.finished_at - t0),
                        category="code_engineering",
                        trace_id=trace_id,
                        tokens_used=max(session_usage["total_tokens"], self.task.tokens_used),
                        succeeded=(self.task.status == "completed"),
                    )
                    lifecycle_manager.reclaim_memory_if_needed()
                except Exception:
                    pass
            except Exception:
                pass
            self._emit()
        return self.task

    def _build_progress_snapshot(self, ws_dir: Path, tracker: Dict[str, Any], missing: List[str]) -> str:
        """Build an exact factual checkpoint surviving failover and context compaction."""
        files_note = ", ".join(self.task.changed_files[-24:]) or "none yet"
        ops_note = self._dedupe_ops(tracker.get("ops"), limit=10)
        checks = tracker.get("verified_checks") or {}
        chk_note = ", ".join(f"{k}->{v}" for k, v in list(checks.items())[-12:]) or "none"
        srvs = [f"{s.get('id')}@{s.get('url')}" for s in (self.task.servers or []) if s.get("alive")]
        srv_note = ", ".join(srvs) if srvs else "none"
        last_err = str(tracker.get("last_error") or "").strip()
        lines = [
            f"Workspace: {ws_dir}",
            f"Files modified ({len(self.task.changed_files)}): {files_note}",
            f"Verified ops: {ops_note}",
            f"Verified HTTP checks: {chk_note}",
            f"Alive servers (reuse, do NOT restart): {srv_note}",
            f"Preview opened: {'yes' if tracker.get('preview_opened') else 'no'}",
        ]
        if last_err:
            lines.append(f"Last error: {last_err}")
        if missing:
            lines.append("Remaining required steps:\n- " + "\n- ".join(missing))
        else:
            lines.append("Remaining required steps: NONE (all empirical verification gates PASSED)")
        return "\n".join(lines)

    def _synthesize_verified_summary(self, tracker: Dict[str, Any]) -> str:
        """Construct an honest summary strictly from verified tool observations (zero fabrication)."""
        checks = tracker.get("verified_checks") or {}
        chk_str = ", ".join(f"{k} ({v})" for k, v in checks.items()) or "verified"
        srvs = [str(s.get("url") or "") for s in (self.task.servers or []) if s.get("alive")]
        srv_str = f" Live server: {', '.join(srvs)}." if srvs else ""
        prev_str = " Browser preview opened." if tracker.get("preview_opened") else ""
        files_str = ", ".join(self.task.changed_files[-12:]) or "workspace files"
        return (
            f"Completed and verified autonomous build across {len(self.task.changed_files)} file(s) "
            f"({files_str}) in {self.task.turn} turns. Verified HTTP checks: {chk_str}.{srv_str}{prev_str}"
        )

    @staticmethod
    def compact_gemini_contents(
        g_contents: List[Any],
        *,
        changed_files: List[str],
        ops: List[str],
        servers: List[Dict[str, Any]],
        verified_checks: Optional[Dict[str, int]] = None,
        preview_opened: bool = False,
    ) -> List[Any]:
        """Compact older Gemini multi-turn payloads while keeping an aligned model-start recent tail."""
        from google.genai import types
        est_chars = sum(len(str(c)) for c in g_contents[1:])
        if not (len(g_contents) > 14 or (len(g_contents) > 9 and est_chars > 32000)):
            return g_contents
        cut = None
        for idx in range(max(1, len(g_contents) - 6), 0, -1):
            if getattr(g_contents[idx], "role", "") == "model":
                cut = idx
                break
        if not (cut and cut > 3):
            return g_contents
        files_note = ", ".join(changed_files[-24:]) or "none yet"
        ops_note = AutonomousSoftwareAgent._dedupe_ops(ops, limit=12)
        srvs = [f"{s.get('id')}@{s.get('url')}" for s in servers if s.get("alive")]
        srv_note = f" | ALIVE SERVERS (reuse): {', '.join(srvs)}" if srvs else ""
        chk_note = ""
        if verified_checks:
            chk_note = " | VERIFIED HTTP (do NOT repeat): " + ", ".join(f"{k}->{v}" for k, v in list(verified_checks.items())[-10:])
        prev_note = " | PREVIEW ALREADY OPENED" if preview_opened else ""
        return [
            g_contents[0],
            types.Content(
                role="model",
                parts=[types.Part.from_text(text="Understood. Earlier file contents compacted; proceeding with tool calls.")],
            ),
            types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text=f"[Compacted turns. Files created: {files_note} | Completed ops: {ops_note}{srv_note}{chk_note}{prev_note}. Do NOT rewrite completed files or re-verify already passed endpoints; finish immediately with a plain-text summary once all required gates pass.]"
                    )
                ],
            ),
            *g_contents[cut:],
        ]


def _compact_tool_result(res: Dict[str, Any]) -> Dict[str, Any]:
    """Keep tool observations compact for context window hygiene while preserving errors & output."""
    if not isinstance(res, dict):
        return {"success": False, "content": str(res)}
    out: Dict[str, Any] = {}
    for k, v in res.items():
        if k == "entries" and isinstance(v, list):
            out[k] = v[:60]
        elif isinstance(v, str) and len(v) > 2800:
            out[k] = v[:2800] + "\n...[truncated]"
        else:
            out[k] = v
    return out


class AutonomousDevManager:
    """Singleton coordinator managing Phase 6 engineering tasks & HUD WebSocket state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tasks: Dict[str, DevTaskState] = {}
        self._active_task_id: Optional[str] = None
        security_gateway.register_cancel_hook("phase6_dev_agent", self.cancel_active_task)

    def _broadcast_task(self, task: DevTaskState) -> None:
        security_gateway._broadcast("dev_task_update", task.to_dict())

    @staticmethod
    def resolve_workspace(
        workspace_name: Optional[str] = None,
        explicit_path: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Path]]:
        if explicit_path:
            ok, reason, p = register_approved_dev_root(explicit_path)
            return ok, reason, p

        slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", (workspace_name or "").strip()).strip("_")
        if not slug:
            slug = f"project_{time.strftime('%Y%m%d_%H%M%S')}"
        base_dev = settings.DEV_WORKSPACES_DIR.resolve(strict=False)
        base_dev.mkdir(parents=True, exist_ok=True)
        cand = base_dev / slug
        cand.mkdir(parents=True, exist_ok=True)
        return True, "OK", cand

    def run_task_sync(
        self,
        goal: str,
        *,
        workspace_name: Optional[str] = None,
        explicit_workspace_path: Optional[str] = None,
        max_turns: Optional[int] = None,
        token_budget: Optional[int] = None,
        max_wall_time_sec: Optional[float] = None,
        auto_wait_approval: bool = True,
    ) -> DevTaskState:
        if security_gateway.is_emergency_stopped():
            t = DevTaskState(
                id=f"dev_{uuid.uuid4().hex[:8]}",
                goal=goal,
                workspace="",
                status="cancelled",
                step="Blocked by Emergency Stop",
                error="Emergency Stop is active. Reset Emergency Stop before running engineering tasks.",
                finished_at=time.time(),
            )
            return t

        ok, reason, ws_path = self.resolve_workspace(workspace_name, explicit_workspace_path)
        if not ok or ws_path is None:
            t = DevTaskState(
                id=f"dev_{uuid.uuid4().hex[:8]}",
                goal=goal,
                workspace=str(explicit_workspace_path or workspace_name or ""),
                status="failed",
                step="Workspace rejected",
                error=reason,
                finished_at=time.time(),
            )
            return t

        task = DevTaskState(
            id=f"dev_{uuid.uuid4().hex[:8]}",
            goal=goal,
            workspace=str(ws_path),
            max_turns=max_turns or settings.DEV_AGENT_MAX_TURNS,
            token_budget=token_budget or settings.DEV_AGENT_TOKEN_BUDGET,
            max_wall_time_sec=float(max_wall_time_sec or settings.DEV_AGENT_MAX_WALL_TIME_SEC),
        )
        with self._lock:
            self._tasks[task.id] = task
            self._active_task_id = task.id

        def _on_approval(app_payload: Dict[str, Any]) -> None:
            task.status = "awaiting_approval"
            task.pending_approval = app_payload
            task.step = f"Awaiting approval: {app_payload.get('description', 'sensitive action')}"
            self._broadcast_task(task)

        def _on_file(kind: str, rel_path: str) -> None:
            if rel_path not in task.changed_files:
                task.changed_files.append(rel_path)

        def _on_term(line: str) -> None:
            task.terminal_tail.append(line)
            if len(task.terminal_tail) > 40:
                task.terminal_tail = task.terminal_tail[-40:]

        executor = DevToolExecutor(
            ws_path,
            owner_task_id=task.id,
            auto_wait_approval=auto_wait_approval,
            cancel_check=lambda: task.cancel_requested or security_gateway.is_emergency_stopped(),
            on_approval_wait=_on_approval,
            on_file_changed=_on_file,
            on_terminal_line=_on_term,
        )
        agent = AutonomousSoftwareAgent(task, executor, on_update=self._broadcast_task)
        try:
            return agent.run(goal)
        except Exception as exc:
            task.status = "failed"
            task.error = str(exc)
            task.finished_at = time.time()
            managed_process_manager.stop_servers_for_owner(task_id=task.id, project_root=ws_path)
            task.servers = managed_process_manager.list_servers()
            self._broadcast_task(task)
            return task
        finally:
            if task.status != "completed":
                managed_process_manager.stop_servers_for_owner(task_id=task.id, project_root=ws_path)
            with self._lock:
                if self._active_task_id == task.id and task.status in ("completed", "failed", "cancelled"):
                    self._active_task_id = None

    def start_task_background(
        self,
        goal: str,
        *,
        workspace_name: Optional[str] = None,
        explicit_workspace_path: Optional[str] = None,
        max_turns: Optional[int] = None,
        token_budget: Optional[int] = None,
        max_wall_time_sec: Optional[float] = None,
    ) -> DevTaskState:
        """Launch autonomous task cleanly on a daemon thread and return initial task state immediately."""
        if security_gateway.is_emergency_stopped():
            return DevTaskState(
                id=f"dev_{uuid.uuid4().hex[:8]}",
                goal=goal,
                workspace="",
                status="cancelled",
                step="Blocked by Emergency Stop",
                error="Emergency Stop is active.",
                finished_at=time.time(),
            )

        ok, reason, ws_path = self.resolve_workspace(workspace_name, explicit_workspace_path)
        if not ok or ws_path is None:
            return DevTaskState(
                id=f"dev_{uuid.uuid4().hex[:8]}",
                goal=goal,
                workspace="",
                status="failed",
                error=reason,
                finished_at=time.time(),
            )

        task = DevTaskState(
            id=f"dev_{uuid.uuid4().hex[:8]}",
            goal=goal,
            workspace=str(ws_path),
            status="planning",
            step="Launching autonomous engineering engine",
            max_turns=max_turns or settings.DEV_AGENT_MAX_TURNS,
            token_budget=token_budget or settings.DEV_AGENT_TOKEN_BUDGET,
            max_wall_time_sec=float(max_wall_time_sec or settings.DEV_AGENT_MAX_WALL_TIME_SEC),
        )
        with self._lock:
            self._tasks[task.id] = task
            self._active_task_id = task.id
        self._broadcast_task(task)

        def _worker():
            def _on_approval(app_payload: Dict[str, Any]) -> None:
                task.status = "awaiting_approval"
                task.pending_approval = app_payload
                task.step = f"Awaiting approval: {app_payload.get('description', 'sensitive action')}"
                self._broadcast_task(task)

            def _on_file(kind: str, rel_path: str) -> None:
                if rel_path not in task.changed_files:
                    task.changed_files.append(rel_path)

            def _on_term(line: str) -> None:
                task.terminal_tail.append(line)
                if len(task.terminal_tail) > 40:
                    task.terminal_tail = task.terminal_tail[-40:]

            executor = DevToolExecutor(
                ws_path,
                owner_task_id=task.id,
                auto_wait_approval=True,
                cancel_check=lambda: task.cancel_requested or security_gateway.is_emergency_stopped(),
                on_approval_wait=_on_approval,
                on_file_changed=_on_file,
                on_terminal_line=_on_term,
            )
            agent = AutonomousSoftwareAgent(task, executor, on_update=self._broadcast_task)
            try:
                agent.run(goal)
            except Exception as exc:
                logger.exception(f"[PHASE6_WORKER] Unhandled exception in task {task.id}: {exc}")
                task.status = "failed"
                task.step = "Internal agent error"
                task.error = str(exc)
                task.finished_at = time.time()
                self._broadcast_task(task)
            finally:
                if task.status != "completed":
                    managed_process_manager.stop_servers_for_owner(task_id=task.id, project_root=ws_path)
                    task.servers = managed_process_manager.list_servers()
                with self._lock:
                    if self._active_task_id == task.id:
                        self._active_task_id = None

        th = threading.Thread(target=_worker, name=f"jarvis-{task.id}", daemon=True)
        th.start()
        return task

    def cancel_active_task(self, task_id: Optional[str] = None) -> Dict[str, Any]:
        ws_owner: Optional[Path] = None
        with self._lock:
            tid = task_id or self._active_task_id
            task = self._tasks.get(tid) if tid else None
            if task:
                if task.workspace:
                    ws_owner = Path(task.workspace)
                if task.status not in ("completed", "failed", "cancelled"):
                    task.cancel_requested = True
                    task.status = "cancelled"
                    task.step = "Cancellation requested — stopping process trees"
                    task.finished_at = time.time()
                    self._broadcast_task(task)
        if task_id:
            stopped_srvs = managed_process_manager.stop_servers_for_owner(task_id=task_id, project_root=ws_owner)
        else:
            stopped_srvs = managed_process_manager.stop_all()
        return {
            "success": True,
            "task_id": tid,
            "stopped_servers": stopped_srvs,
            "message": "Autonomous task and managed dev servers cancelled cleanly.",
        }

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            t = self._tasks.get(task_id)
            return t.to_dict() if t else None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            active = self._tasks.get(self._active_task_id) if self._active_task_id else None
            recent = sorted(self._tasks.values(), key=lambda x: x.started_at, reverse=True)[:5]
            roots = [str(p) for p in get_approved_dev_roots()]
        return {
            "active_task": active.to_dict() if active else None,
            "recent_tasks": [t.to_dict() for t in recent],
            "approved_dev_workspaces": roots,
            "managed_servers": managed_process_manager.list_servers(),
            "isolation": windows_sandbox.get_isolation_capabilities(),
        }


dev_manager = AutonomousDevManager()

__all__ = [
    "AutonomousSoftwareAgent",
    "AutonomousDevManager",
    "DevTaskState",
    "dev_manager",
    "parse_react_text",
]
