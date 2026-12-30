"""
Phase 15 Freefall Execution Modes (`autonomous` | `guide` | `preview`)
plus hardware-aware resource optimization & offline capability transparency.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

from ..config import settings
from ..security.gateway import ACTION_TIERS, security_gateway
from ..security.redaction import strip_credentials

logger = logging.getLogger("jarvis.phase15.modes")

MODE_STATE_FILE = (Path(settings.DATA_DIR) / "phase15_mode.json").resolve()


class ExecutionMode(str, Enum):
    AUTONOMOUS = "autonomous"
    GUIDE = "guide"
    PREVIEW = "preview"


VALID_MODES = tuple(m.value for m in ExecutionMode)

# Safe read-only / informational actions allowed to execute in ALL modes (including Guide & Preview).
READ_ONLY_ACTIONS = frozenset(
    {
        "weather",
        "current_time",
        "math_evaluate",
        "document_query",
        "document_summarize",
        "document_compare",
        "document_extract_requirements",
        "memory_recall",
        "memory_summary",
        "reminder_list",
        "task_list",
        "note_list",
        "note_search",
        "daily_summary",
        "gmail_list",
        "gmail_read",
        "file_find",
        "file_read",
        "file_summarize",
        "screen_vision",
        "camera_capture",
        "uia_inspect",
        "change_gate_check",
        "get_screen_brightness",
        "get_speaker_volume",
        "whatsapp_check_unread",
        "whatsapp_read_unread",
    }
)


def is_read_only_action(canonical_action: str, fn_name: str = "") -> bool:
    act = (canonical_action or "").lower().strip()
    fn = (fn_name or "").lower().strip()
    if act in READ_ONLY_ACTIONS or fn in (
        "get_weather",
        "get_current_time",
        "get_screen_brightness",
        "get_speaker_volume",
        "document_qa_or_action",
        "inspect_screen",
        "inspect_camera",
    ):
        return True
    if fn == "gmail_action" and act in ("gmail_list", "gmail_read"):
        return True
    return False


class ExecutionModeManager:
    """Thread-safe persisted selector for Freefall execution modes."""

    def __init__(self, state_path: Path = MODE_STATE_FILE) -> None:
        self._lock = threading.RLock()
        self._state_path = state_path
        self._mode = ExecutionMode.AUTONOMOUS
        self._updated_at = time.time()
        self._mode_stats: Dict[str, int] = {"autonomous": 0, "guide": 0, "preview": 0}
        self._load()

    def _load(self) -> None:
        try:
            if self._state_path.exists():
                data = json.loads(self._state_path.read_text(encoding="utf-8"))
                raw = str(data.get("mode") or "autonomous").lower().strip()
                if raw in VALID_MODES:
                    self._mode = ExecutionMode(raw)
        except Exception:
            self._mode = ExecutionMode.AUTONOMOUS

    def _save(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps({"mode": self._mode.value, "updated_at": self._updated_at}, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.debug("Could not persist phase15 mode: %s", exc)

    def get_mode(self) -> str:
        with self._lock:
            return self._mode.value

    def set_mode(self, mode: str, *, source: str = "user") -> Dict[str, Any]:
        raw = (mode or "").lower().strip()
        aliases = {
            "auto": "autonomous",
            "act": "autonomous",
            "execute": "autonomous",
            "walkthrough": "guide",
            "coach": "guide",
            "assist": "guide",
            "dry_run": "preview",
            "dry-run": "preview",
            "plan": "preview",
            "explain": "preview",
        }
        raw = aliases.get(raw, raw)
        if raw not in VALID_MODES:
            return {
                "success": False,
                "error": f"Unknown mode '{mode}'. Valid modes: {', '.join(VALID_MODES)}.",
                "mode": self.get_mode(),
            }
        with self._lock:
            self._mode = ExecutionMode(raw)
            self._updated_at = time.time()
            self._save()
        logger.info("Phase 15 execution mode switched to '%s' (source=%s).", raw, source)
        security_gateway._broadcast("execution_mode_update", self.get_status())
        return {"success": True, **self.get_status()}

    def record_use(self, mode: Optional[str] = None) -> None:
        with self._lock:
            m = mode or self._mode.value
            if m in self._mode_stats:
                self._mode_stats[m] += 1

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            descriptions = {
                "autonomous": "Executes authorized tasks independently (ApprovalStore & E-STOP enforced).",
                "guide": "Read-only: observes the screen and guides you step by step without clicking or editing.",
                "preview": "Dry-run: explains planned actions, risk tier, and approvals before performing anything.",
            }
            return {
                "mode": self._mode.value,
                "description": descriptions[self._mode.value],
                "valid_modes": list(VALID_MODES),
                "updated_at": self._updated_at,
                "usage_counts": dict(self._mode_stats),
                "security_enforced": True,
            }


execution_mode_manager = ExecutionModeManager()


def preview_planned_tools(
    goal: str,
    planned_calls: List[Dict[str, Any]],
    *,
    mode: str = "preview",
) -> Dict[str, Any]:
    """Build a structured, credential-redacted dry-run preview without executing side effects."""
    items: List[Dict[str, Any]] = []
    lines: List[str] = []
    for idx, call in enumerate(planned_calls, 1):
        fn_name = str(call.get("fn_name") or call.get("action") or "unknown")
        canonical = str(call.get("canonical_action") or fn_name)
        args = call.get("args") or {}
        tier = str(ACTION_TIERS.get(canonical, "low"))
        ro = is_read_only_action(canonical, fn_name)
        requires_approval = (not ro) and tier in ("medium", "high")
        safe_args = {
            k: strip_credentials(str(v))[:80]
            for k, v in (args.items() if isinstance(args, dict) else [])
            if k != "raw_prompt"
        }
        items.append(
            {
                "step": idx,
                "tool": fn_name,
                "canonical_action": canonical,
                "read_only": ro,
                "risk_tier": tier,
                "requires_approval": requires_approval,
                "args_preview": safe_args,
            }
        )
        arg_summary = ", ".join(f"{k}={v!r}" for k, v in list(safe_args.items())[:3])
        app_flag = " [approval required]" if requires_approval else (" [read-only]" if ro else "")
        lines.append(f"{idx}. {fn_name}({arg_summary}) — risk={tier}{app_flag}")

    header = (
        f"Preview Mode — nothing was executed yet, sir. Here is my plan for \"{strip_credentials(goal)[:90]}\":"
        if mode == "preview"
        else f"Dry-run plan for \"{strip_credentials(goal)[:90]}\":"
    )
    speech = header + "\n" + "\n".join(lines) + "\nSwitch to Autonomous Mode (or confirm) when you want me to run it."
    return {
        "success": True,
        "handled": True,
        "mode": mode,
        "executed": False,
        "preview_plan": items,
        "speech_response": speech,
    }


def guide_user_on_screen(
    goal: str,
    *,
    lang: str = "auto",
    planned_calls: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Freefall Guide Mode: Observe live masked desktop + compact UIA #N elements (STRICTLY READ-ONLY)
    and return step-by-step instructions for the user in EN / Telugu / Tenglish.
    """
    if security_gateway.is_emergency_stopped():
        return {
            "success": False,
            "blocked": True,
            "mode": "guide",
            "executed": False,
            "speech_response": "Guide Mode paused: Emergency Stop is active, sir.",
        }

    from ..phase11.local_llm import local_llm_engine
    from ..phase14.change_gate import change_gate
    from ..phase14.uia_indexer import uia_indexer

    frame, _ = change_gate.capture(force=True)
    if frame is None:
        return {
            "success": False,
            "mode": "guide",
            "executed": False,
            "speech_response": "Could not observe the screen right now, sir.",
        }

    uia_snap = uia_indexer.snapshot(hwnd=frame.hwnd or None, max_depth=5, max_elements=35, deadline_sec=2.0)
    sensitive_active = frame.title == "[REDACTED SENSITIVE WINDOW]" or uia_snap.backend == "masked_sensitive"
    controls_txt = (
        "(Sensitive window masked — no control labels read for your privacy.)"
        if sensitive_active
        else uia_snap.compact_text(max_lines=25)
    )
    plan_hint = ""
    if planned_calls:
        plan_hint = "SUGGESTED INTENT: " + ", ".join(str(c.get("fn_name") or c.get("action")) for c in planned_calls[:4]) + "\n"

    sys_prompt = (
        "You are J.A.R.V.I.S. in GUIDE MODE (strictly read-only coach on Windows 11). "
        "Do NOT claim you clicked, typed, or ran anything! Give concise, clear, numbered step-by-step "
        "instructions (2 to 5 steps) telling the user exactly what to click/press/type based on the visible "
        "active window and UIA controls. Match the user's language (English, Telugu, or Tenglish). "
        "If the visible window is sensitive/masked, advise safely without guessing private fields."
    )
    user_prompt = (
        f"USER GOAL: {strip_credentials(goal)[:600]}\n"
        f"LANGUAGE PREFERENCE: {lang}\n"
        f"ACTIVE WINDOW: {frame.title!r} ({frame.process})\n"
        f"{plan_hint}"
        f"VISIBLE UI CONTROLS (compact read-only):\n{controls_txt}\n\n"
        "Provide the step-by-step guidance now."
    )

    guide_text = ""
    provider = "fallback"
    if local_llm_engine.is_effectively_offline():
        res = local_llm_engine.generate_chat(user_prompt, system_prompt=sys_prompt, max_tokens=260, temperature=0.2, use_rag=False)
        guide_text = str(res.get("text") or "").strip()
        provider = str(res.get("provider") or "local_llm")
    else:
        from ..services.ai_failover import ai_failover
        from ..services.gemini_service import gemini_service, get_ordered_models, is_model_hard_skipped, record_model_error
        from ..services.groq_service import groq_service

        if gemini_service.is_available and gemini_service.client and ai_failover.gemini_breaker.allow_request():
            from google.genai import types

            for m_name in get_ordered_models(settings.GEMINI_MODEL):
                if is_model_hard_skipped(m_name):
                    continue
                try:
                    resp = gemini_service.client.models.generate_content(
                        model=m_name,
                        contents=user_prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=sys_prompt,
                            temperature=0.2,
                            max_output_tokens=360,
                        ),
                    )
                    guide_text = (resp.text or "").strip()
                    provider = f"gemini:{m_name}"
                    if guide_text:
                        break
                except Exception as exc:
                    record_model_error(m_name, exc)

        if not guide_text and groq_service.is_available and groq_service.client:
            for q_model in groq_service._candidate_models():
                try:
                    resp = groq_service.client.chat.completions.create(
                        model=q_model,
                        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                        temperature=0.2,
                        max_tokens=320,
                    )
                    guide_text = groq_service._clean_output(resp.choices[0].message.content)
                    provider = f"groq:{q_model}"
                    if guide_text:
                        break
                except Exception:
                    continue

        if not guide_text and local_llm_engine.is_model_available():
            res = local_llm_engine.generate_chat(user_prompt, system_prompt=sys_prompt, max_tokens=260, temperature=0.2, use_rag=False)
            guide_text = str(res.get("text") or "").strip()
            provider = str(res.get("provider") or "local_llm")

    if not guide_text:
        guide_text = (
            f"Guide Mode (active window: '{frame.title}'): "
            f"1. Bring the target application to focus. "
            f"2. Locate the control needed for '{strip_credentials(goal)[:60]}'. "
            f"3. Perform the action manually, or switch to Autonomous Mode when ready."
        )

    execution_mode_manager.record_use("guide")
    return {
        "success": True,
        "handled": True,
        "mode": "guide",
        "executed": False,
        "sensitive_window_masked": sensitive_active,
        "active_window": frame.title,
        "uia_count": len(uia_snap.elements),
        "provider": provider,
        "speech_response": f"[Guide Mode — no action executed]\n{guide_text}",
    }


def get_offline_capabilities_matrix() -> Dict[str, Any]:
    """Transparent capability split: 100% offline local vs internet-required."""
    from ..phase11.local_llm import local_llm_engine

    st = local_llm_engine.get_status()
    return {
        "local_model_present": bool(st.get("model_available") or st.get("available") or local_llm_engine.is_model_available()),
        "models": st.get("models", []),
        "effectively_offline": bool(st.get("effectively_offline")),
        "offline_supported": [
            "Conversational Q&A & short reasoning (Qwen2.5-1.5B-Instruct Q4_K_M, n_ctx=2048)",
            "Offline STT (cached faster-whisper:small, multilingual EN/TE/auto)",
            "Offline TTS fallback (Windows SAPI5 local voices)",
            "Local PDF text/OCR extraction & Q&A via Phase 12 + FTS5 RAG",
            "Local Windows desktop control (launch apps, UIA #N, ChangeGate, Notepad, Calculator, Brightness/Volume/Lock)",
            "Local SQLite memory, reminders, tasks, notes & Merkle audit logs",
        ],
        "internet_required": [
            "Gmail live inbox listing/reading/opening (Google OAuth API)",
            "Live weather forecasts & current web search / deep research",
            "External websites & autonomous browsing outside localhost",
            "Online Fish Audio personal voice synthesis (falls back to SAPI5 offline)",
            "Large full-stack autonomous coding builds (recommended on Gemini/Groq; 1.5B local model has small context)",
        ],
        "local_model_limitations": [
            "Qwen2.5-1.5B Q4_K_M is optimized for 7.6 GB RAM — lower coding/multilingual nuance than Gemini/Groq.",
            "Strict 2048-token context window; large PDFs are answered from top retrieved FTS5 chunks.",
            "Mutual eviction unloads Whisper when Qwen loads (and vice versa) to avoid RAM thrashing.",
            "Idle unload releases Qwen after 180s inactivity or below 320 MB free RAM.",
        ],
    }


def get_hardware_optimization_status() -> Dict[str, Any]:
    """Live CPU/RAM/model/buffer footprint snapshot tuned for 7.6 GB RAM Windows 11."""
    from ..phase11.local_llm import local_llm_engine
    from ..phase14.change_gate import change_gate

    vm = psutil.virtual_memory()
    proc = psutil.Process()
    cg = change_gate.get_status()
    return {
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "ram_available_gb": round(vm.available / (1024 ** 3), 2),
        "ram_used_pct": round(vm.percent, 1),
        "cpu_percent": round(psutil.cpu_percent(interval=0.05), 1),
        "backend_rss_mb": round(proc.memory_info().rss / (1024 ** 2), 1),
        "change_gate_buffer_kb": cg.get("approx_buffer_kb", 0.0),
        "change_gate_skipped_unchanged": cg.get("skipped_unchanged", 0),
        "local_llm_loaded": bool(local_llm_engine._llm is not None),
        "idle_unload_sec": 180,
        "cloud_screen_streaming": False,
    }
