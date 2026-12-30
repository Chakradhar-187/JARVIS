"""
Phase 6 Engineering Request Classifier & Workspace Resolver.

Routes complex multi-file software development & full-stack build requests to the
Autonomous Software Engineering Engine while leaving all fast Phase 1-5 desktop,
browser, Notepad, WhatsApp, email, and personal assistant commands untouched.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from ..security.gateway import security_gateway
from .agent_engine import dev_manager

_BUILD_VERBS = re.compile(
    r"\b(?:build|create|develop|scaffold|architect|implement|generate|make|construct)\b",
    re.IGNORECASE,
)

_FIX_VERBS = re.compile(
    r"\b(?:fix|debug|repair|rebuild|compile|typecheck|patch|refactor|verify|restart)\b",
    re.IGNORECASE,
)

_PROJECT_NOUNS = re.compile(
    r"\b(?:website|web\s*app|webapp|full[\-\s]?stack|frontend|backend|rest\s*api|api\s*server|"
    r"software\s+project|web\s+project|application\s+using|dashboard\s+app|management\s+website|"
    r"fastapi\s+app|express\s+app|react\s+app|vite\s+app)\b",
    re.IGNORECASE,
)

_WORKSPACE_ENGINEERING_SIGNALS = re.compile(
    r"\b(?:workspace|npm\s+run|tsc\b|syntax\s+error|type\s*error|build\s*/?\s*compile|compile\s+error|"
    r"dev_run_command|dev_start_server|dev_check_server|source\s+file|production\s+bundle)\b",
    re.IGNORECASE,
)

_STACK_SIGNALS = re.compile(
    r"\b(?:react|typescript|vite|express|node\.?js|fastapi|sqlite|html\s*(?:,|and)\s*css)\b",
    re.IGNORECASE,
)

_DESKTOP_EXCLUSIONS = re.compile(
    r"\b(?:in\s+notepad|into\s+notepad|open\s+notepad|whatsapp|generate\s+(?:an?\s+)?(?:image|picture|photo|painting)|"
    r"remind\s+me|create\s+a\s+reminder|create\s+(?:a\s+)?task\s+(?:to|for)|take\s+a\s+note|"
    r"youtube|brightness|volume|weather|lock\s+(?:my|the)\s+(?:screen|laptop|pc))\b",
    re.IGNORECASE,
)

# Distinguish informational/conceptual questions ("How can I build a full-stack website?")
# from genuine project execution directives unless explicit workspace path is provided.
_CONCEPTUAL_QUESTION_RE = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+(?:explain|tell\s+me|describe|teach|show\s+how)|"
    r"how\s+(?:can|do|does|would|should|might)\s+(?:i|you|we|one|a\s+developer)\b|"
    r"what\s+(?:is|are|does)\b|why\s+(?:do|does|is|are|should)\b|"
    r"(?:explain|describe|compare|summarize|outline|discuss)\s+(?:how\s+to\s+|the\s+(?:architecture|steps|process)\s+(?:of|to)\s+)?)",
    re.IGNORECASE,
)

_EXPLICIT_EXECUTE_RE = re.compile(
    r"(?:\b(?:inside|into|under)\s+(?:[A-Za-z]:\\|\S*\s*workspace|sandbox|approved)\b|"
    r"^(?:please\s+|jarvis\s+)?(?:build|create|develop|scaffold|implement|make)\s+(?:a|an|the|this|me\s+a)\s+)",
    re.IGNORECASE,
)


def is_engineering_request(prompt: str) -> bool:
    """Return True only for genuine multi-step software project / workspace build directives, never pure questions."""
    text = (prompt or "").strip()
    if len(text) < 12:
        return False

    has_explicit_ws = bool(
        re.search(r"[A-Za-z]:\\", text)
        or re.search(r"\b(?:workspace|sandbox)\b", text, re.IGNORECASE)
    )
    if _CONCEPTUAL_QUESTION_RE.search(text) and not has_explicit_ws:
        return False
    if text.endswith("?") and not _EXPLICIT_EXECUTE_RE.search(text) and not has_explicit_ws:
        return False

    if _DESKTOP_EXCLUSIONS.search(text):
        if not _PROJECT_NOUNS.search(text):
            return False

    has_build = bool(_BUILD_VERBS.search(text))
    has_fix = bool(_FIX_VERBS.search(text))
    has_proj = bool(_PROJECT_NOUNS.search(text))
    has_ws_sig = bool(_WORKSPACE_ENGINEERING_SIGNALS.search(text))
    stack_hits = len(_STACK_SIGNALS.findall(text))

    if has_build and has_proj:
        return True
    if has_build and stack_hits >= 2:
        return True
    if has_fix and (has_ws_sig or has_proj or stack_hits >= 1):
        return True
    return False


def _parse_workspace_args(prompt: str) -> Dict[str, Optional[str]]:
    """Extract optional approved workspace path or slug from conversational prompt."""
    # Explicit Windows path hint e.g. inside "C:\...\workspace"
    m_path = re.search(
        r"""(?:in|into|inside|under|at)\s+["']?([A-Za-z]:\\[^"'\n]+?)(?:["']|\s+(?:using|with)\b|$)""",
        prompt,
        re.IGNORECASE,
    )
    if m_path:
        raw_p = m_path.group(1).strip().rstrip(".,;")
        return {"explicit_path": raw_p, "workspace_name": None}

    # Named workspace slug e.g. "inside task_manager workspace"
    m_slug = re.search(
        r"(?:named|called|workspace)\s+['\"]?([a-zA-Z0-9_\-]{3,40})['\"]?",
        prompt,
        re.IGNORECASE,
    )
    if m_slug:
        cand = m_slug.group(1).strip()
        if cand.lower() not in ("a", "the", "my", "this", "dedicated", "approved", "test"):
            return {"explicit_path": None, "workspace_name": cand}

    return {"explicit_path": None, "workspace_name": None}


def dispatch_engineering_chat(prompt: str) -> Optional[Dict[str, Any]]:
    """If *prompt* is a Phase 6 engineering request, launch it cleanly via dev_manager."""
    if not is_engineering_request(prompt):
        return None

    if security_gateway.is_emergency_stopped():
        return {
            "handled": True,
            "blocked": True,
            "action": "security_blocked",
            "speech_response": "Blocked: Emergency Stop is active. Reset Emergency Stop to run engineering builds, sir.",
        }

    # If user explicitly asks to build from an attached/uploaded PDF, hand off with extracted requirements!
    if re.search(r"\b(?:pdf|document|spec|specification|requirements?|uploaded|attached)\b", prompt, re.IGNORECASE):
        try:
            from ..phase12.document_intelligence import document_intelligence

            if document_intelligence.list_documents(active_only=True):
                return document_intelligence.build_project_from_document(prompt)
        except Exception:
            pass

    hints = _parse_workspace_args(prompt)
    task = dev_manager.start_task_background(
        prompt,
        workspace_name=hints.get("workspace_name"),
        explicit_workspace_path=hints.get("explicit_path"),
    )
    if task.status == "failed" or task.status == "cancelled":
        return {
            "handled": True,
            "action": "dev_task_rejected",
            "task": task.to_dict(),
            "speech_response": f"Engineering workspace check rejected the request: {task.error}",
        }

    return {
        "handled": True,
        "action": "dev_task_started",
        "task_id": task.id,
        "task": task.to_dict(),
        "speech_response": (
            f"Initiating autonomous software engineering pipeline in workspace '{task.workspace}' "
            f"(Task {task.id}), sir. Live build steps, file changes, terminal output, and any required "
            f"dependency approvals will appear on your HUD."
        ),
    }


__all__ = ["is_engineering_request", "dispatch_engineering_chat"]
