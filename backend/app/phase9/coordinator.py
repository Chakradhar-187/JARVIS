"""
JARVIS Phase 9 — Bounded Multi-Agent Coordinator & OperativeAgent Delegation.

Adapted modularly in pure Python from OpenJarvis `OperativeAgent` and
coordinator patterns (`Apache License 2.0`):
  - Coordinates specialized capabilities sequentially without unnecessary
    parallel LLM calls (`coding`, `research`, `scheduler`, `monitor`)
  - Shares Phase 8 Memory/RAG context + TraceStore trace attribution
  - Supports checkpointed multi-step operative pipelines with pause/resume/cancel
  - Enforces Phase 5 SecurityGateway, ApprovalStore & Emergency Stop end-to-end
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from ..phase6.intent_router import dispatch_engineering_chat, is_engineering_request
from ..phase8.memory_rag import memory_rag
from ..phase8.trace_store import trace_store
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.types import SecurityEventType
from .deep_research import deep_research_agent
from .proactive import proactive_assistant
from .scheduler import persistent_scheduler

logger = logging.getLogger("jarvis.phase9.coordinator")


class MultiAgentCoordinator:
    """Bounded orchestrator delegating tasks sequentially across JARVIS specialists."""

    SPECIALISTS = ("coding", "research", "scheduler", "monitor", "operative")

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_delegations: Dict[str, Dict[str, Any]] = {}
        self._history: List[Dict[str, Any]] = []
        persistent_scheduler.register_checkpoint_runner("operative_workflow", self._run_operative_step)
        security_gateway.register_cancel_hook("phase9_coordinator", self.cancel_all)

    def cancel_all(self) -> None:
        with self._lock:
            for item in self._active_delegations.values():
                if item.get("status") == "running":
                    item["status"] = "cancelled"
                    item["finished_at"] = time.time()

    def _run_operative_step(self, step_idx: int, step_spec: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
        """Execute one checkpointed step inside a bounded multi-agent operative pipeline."""
        specialist = str(step_spec.get("specialist") or "research")
        action_input = dict(step_spec.get("input") or {})
        prior = state.get("shared_context", {})

        if specialist == "research":
            topic = str(action_input.get("topic") or state.get("goal") or "")
            res = deep_research_agent.run_research(
                topic,
                seed_urls=action_input.get("seed_urls"),
                allow_loopback_sources=bool(action_input.get("allow_loopback_sources", False)),
                generate_pdf=bool(action_input.get("generate_pdf", False)),
                pdf_output_dir=action_input.get("pdf_output_dir"),
                source="coordinator_operative",
            )
            if res.get("success"):
                prior["last_research"] = {
                    "report_id": res.get("report_id"),
                    "summary": res.get("summary"),
                    "citations": res.get("citations", [])[:5],
                    "markdown_path": res.get("markdown_path"),
                }
                state["shared_context"] = prior
            return {"success": bool(res.get("success")), "state": state, "tokens_used": int(res.get("tokens_used") or 0), "error": res.get("error", "")}

        if specialist == "scheduler":
            res = persistent_scheduler.schedule_job(
                name=str(action_input.get("name") or "Operative Scheduled Task"),
                job_type=str(action_input.get("job_type") or "reminder"),
                payload=dict(action_input.get("payload") or {"title": action_input.get("title") or prior.get("last_research", {}).get("summary", "Task")}),
                schedule_text=str(action_input.get("schedule_text") or "in 1 hour"),
                created_by="coordinator",
            )
            if res.get("success"):
                prior["last_job_id"] = (res.get("job") or {}).get("id")
                state["shared_context"] = prior
            return {"success": bool(res.get("success")), "state": state, "tokens_used": 0, "error": res.get("error", "")}

        if specialist == "monitor":
            res = proactive_assistant.check_website_monitor(str(action_input.get("monitor_id") or "")) if action_input.get("monitor_id") else proactive_assistant.summarize_project_progress()
            prior["last_monitor"] = res
            state["shared_context"] = prior
            return {"success": bool(res.get("success")), "state": state, "tokens_used": 0, "error": res.get("error", "")}

        if specialist == "memory_note":
            key = str(action_input.get("key") or "operative_note")
            val = str(action_input.get("value") or prior.get("last_research", {}).get("summary") or "Completed")
            res = memory_rag.memory.upsert_fact("project", key, val[:800], trust="explicit", source="coordinator")
            return {"success": bool(res.get("success")), "state": state, "tokens_used": 0, "error": res.get("error", "")}

        return {"success": False, "error": f"Unsupported specialist step '{specialist}'"}

    def delegate(
        self,
        *,
        specialist: str,
        goal: str,
        params: Optional[Dict[str, Any]] = None,
        source: str = "phase9_coordinator",
    ) -> Dict[str, Any]:
        """Delegate bounded work sequentially to a specialist with unified trace + memory sharing."""
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}

        spec = (specialist or "").strip().lower()
        if spec not in self.SPECIALISTS:
            return {"success": False, "error": f"Unknown specialist '{specialist}'."}

        dec = security_gateway.check_action("agent_delegate", {"specialist": spec, "goal": goal[:180]}, source=source)
        if dec.blocked:
            return {"success": False, "blocked": True, "error": dec.reason, "speech_response": dec.reason}

        did = f"agent_{uuid.uuid4().hex[:8]}"
        t0 = time.time()
        entry = {
            "id": did,
            "specialist": spec,
            "goal": goal[:200],
            "status": "running",
            "started_at": t0,
            "finished_at": None,
        }
        with self._lock:
            self._active_delegations[did] = entry

        args = dict(params or {})
        trace_id = trace_store.start_trace(source=source, query=f"[{spec}] {goal}", model=f"coordinator:{spec}", provider="phase9")
        try:
            mem_ctx, _ = memory_rag.build_context_block(goal, max_facts=3, max_chunks=2, max_chars=900)
            res: Dict[str, Any]
            if spec == "research":
                res = deep_research_agent.run_research(
                    goal,
                    seed_urls=args.get("seed_urls"),
                    allow_loopback_sources=bool(args.get("allow_loopback_sources", False)),
                    generate_pdf=bool(args.get("generate_pdf", False)),
                    pdf_output_dir=args.get("pdf_output_dir"),
                    source=source,
                )
            elif spec == "scheduler":
                res = persistent_scheduler.schedule_job(
                    name=str(args.get("name") or goal[:80]),
                    job_type=str(args.get("job_type") or "reminder"),
                    payload=dict(args.get("payload") or {"title": goal}),
                    schedule_text=str(args.get("schedule_text") or goal),
                    created_by="coordinator",
                )
            elif spec == "monitor":
                if args.get("url"):
                    res = proactive_assistant.add_website_monitor(
                        name=str(args.get("name") or goal[:60]),
                        url=str(args["url"]),
                        interval_sec=int(args.get("interval_sec") or 300),
                        allow_loopback=bool(args.get("allow_loopback", False)),
                    )
                else:
                    res = proactive_assistant.generate_daily_briefing(announce=bool(args.get("announce", False)))
            elif spec == "coding":
                eng = dispatch_engineering_chat(goal)
                res = {"success": bool(eng and eng.get("handled") and not eng.get("blocked")), **(eng or {"speech_response": "Routed to engineering orchestrator."})}
            else:
                # Bounded sequential operative pipeline
                steps = list(args.get("steps") or [{"name": "research", "specialist": "research", "input": {"topic": goal}}])[:6]
                cp = persistent_scheduler.create_checkpoint_task(
                    task_type="operative_workflow",
                    title=goal[:120],
                    steps=steps,
                    initial_state={"goal": goal, "memory_context": mem_ctx, "shared_context": {}},
                )
                res = persistent_scheduler.run_checkpoint_task(cp["task_id"])

            ok = bool(res.get("success"))
            entry["status"] = "completed" if ok else ("cancelled" if res.get("cancelled") else "failed")
            entry["finished_at"] = time.time()
            trace_store.finish_trace(
                trace_id,
                status=entry["status"],
                response_preview=str(res.get("speech_response") or res.get("summary") or "")[:500],
                latency_ms=(entry["finished_at"] - t0) * 1000.0,
                total_tokens=int(res.get("tokens_used") or 0),
            )
            audit_logger.log_event(
                SecurityEventType.TOOL_EXECUTED,
                source=source,
                action="agent_delegate",
                status="ok" if ok else "failed",
                content_preview=f"specialist={spec} goal={goal[:100]}",
            )
            return {"success": ok, "delegation_id": did, "specialist": spec, **res}
        finally:
            with self._lock:
                self._active_delegations.pop(did, None)
                self._history.insert(0, entry)
                self._history = self._history[:30]

    def try_route_chat(self, prompt: str) -> Optional[Dict[str, Any]]:
        """Natural-language entrypoint for Phase 9 research, scheduling, briefing & monitoring."""
        raw = (prompt or "").strip()
        low = raw.lower()
        if not raw or len(raw) < 6:
            return None
        if is_engineering_request(raw):
            return None

        # Deep Research trigger
        m_res = re.match(
            r"^(?:do|run|start|perform|conduct)?\s*(?:a\s+)?deep\s+research\s+(?:on|about|into)\s+(.+)$",
            raw,
            re.IGNORECASE,
        ) or re.match(r"^research\s+(?:in\s+detail\s+)?(?:about\s+|on\s+)?(.+)$", raw, re.IGNORECASE)
        if m_res:
            try:
                from ..phase11.local_llm import local_llm_engine

                if local_llm_engine.is_effectively_offline():
                    return {
                        "handled": True,
                        "success": False,
                        "offline_blocked": True,
                        "speech_response": (
                            "Sir, JARVIS is currently offline, so deep web research and live external searches "
                            "require an active internet connection. Offline local file, memory, and Windows tasks remain available."
                        ),
                    }
            except Exception:
                pass
            topic = m_res.group(1).strip()
            gen_pdf = bool(re.search(r"\b(?:pdf|generate\s+pdf|export\s+pdf)\b", low))
            topic_clean = re.sub(r"\b(?:and\s+(?:generate|create|export)\s+(?:a\s+)?pdf(?:\s+report)?)\b", "", topic, flags=re.IGNORECASE).strip()
            return {"handled": True, **self.delegate(specialist="research", goal=topic_clean or topic, params={"generate_pdf": gen_pdf}, source="chat_phase9")}

        # Scheduled recurring task / briefing
        m_rec = re.search(
            r"^(?:schedule|run)\s+(?:a\s+)?(?:recurring\s+)?(briefing|gmail\s+summary|project\s+summary|research)\s+(?:on\s+(.+?)\s+)?(every\s+.+|daily\s+at\s+.+|cron\s+.+)$",
            raw,
            re.IGNORECASE,
        )
        if m_rec:
            kind_raw = m_rec.group(1).lower()
            topic = (m_rec.group(2) or "").strip()
            when = m_rec.group(3).strip()
            jtype = "briefing" if "briefing" in kind_raw else ("gmail_summary" if "gmail" in kind_raw else ("project_summary" if "project" in kind_raw else "research"))
            out = persistent_scheduler.schedule_job(
                name=f"Scheduled {kind_raw}" + (f": {topic}" if topic else ""),
                job_type=jtype,
                payload={"topic": topic} if topic else {},
                schedule_text=when,
                created_by="chat",
            )
            return {"handled": True, **out}

        # Monitor website command
        m_mon = re.search(r"^monitor\s+(?:website\s+)?(https?://\S+)(?:\s+as\s+(.+))?$", raw, re.IGNORECASE)
        if m_mon:
            url = m_mon.group(1).strip().rstrip(".,;")
            name = (m_mon.group(2) or url).strip()
            out = proactive_assistant.add_website_monitor(name=name, url=url, schedule_job=True)
            return {"handled": True, **out}

        # Proactive morning briefing / inbox summary on explicit request
        if any(p in low for p in ("morning briefing", "proactive briefing", "proactive summary")):
            out = proactive_assistant.generate_daily_briefing(include_gmail=True, announce=True)
            return {"handled": True, **out}

        return None

    def get_hud_state(self) -> Dict[str, Any]:
        with self._lock:
            active = list(self._active_delegations.values())
            hist = list(self._history[:15])
        return {
            "active_agents": active,
            "recent_agents": hist,
            "scheduler": persistent_scheduler.get_hud_state(),
            "research_reports": deep_research_agent.list_reports(limit=15),
            "proactive_config": proactive_assistant.get_config(),
            "monitors": proactive_assistant.list_website_monitors(),
            "notifications": proactive_assistant.list_notifications(limit=20),
        }


multi_agent_coordinator = MultiAgentCoordinator()
