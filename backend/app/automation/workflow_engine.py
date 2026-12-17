"""
JARVIS Universal Workflow Engine
Orchestrates multi-step desktop and browser automation sequences.
Breaks down compound directives, reports step-by-step progress,
handles profile disambiguation, and enforces user confirmations.
"""

from . import desktop_init
import time
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, field, asdict

from .app_registry import app_registry
from .window_manager import window_manager
from .windows_ui_automation import windows_ui_automation
from .input_controller import input_controller
from .browser_manager import browser_manager
from .clipboard_service import clipboard_service
from .screenshot_service import screenshot_service
from .security_guard import security_guard

@dataclass
class WorkflowStep:
    step_id: int
    action: str
    description: str
    params: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending | running | completed | failed | blocked | awaiting_user
    result: Optional[Any] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

@dataclass
class WorkflowExecutionResult:
    workflow_id: str
    directive: str
    status: str  # completed | failed | paused_confirmation | paused_selection | emergency_stopped
    total_steps: int
    completed_steps: int
    steps: List[WorkflowStep]
    message: str
    prompt_for_user: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["steps"] = [s.to_dict() for s in self.steps]
        return d

class WorkflowEngine:
    def __init__(self):
        pass

    def execute_single_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Validates and executes a single allowlisted automation directive."""
        from ..security.gateway import security_gateway
        # Security check (fail-closed)
        check = security_guard.check_action(action, params)
        if check.blocked:
            return {"success": False, "blocked": True, "error": check.reason}
        if check.requires_confirmation:
            return {
                "success": False,
                "requires_confirmation": True,
                "prompt": check.confirmation_prompt,
                "action": action,
                "params": params
            }

        # Dispatch with audit trail
        try:
            if action == "launch_app":
                app_target = params.get("app") or params.get("target") or ""
                args = params.get("args")
                return app_registry.launch(app_target, args=args)

            elif action == "focus_window":
                target = params.get("target") or params.get("window") or ""
                return window_manager.focus_window(target)

            elif action == "minimize_window":
                target = params.get("target") or params.get("window") or ""
                return window_manager.minimize_window(target)

            elif action == "maximize_window":
                target = params.get("target") or params.get("window") or ""
                return window_manager.maximize_window(target)

            elif action == "restore_window":
                target = params.get("target") or params.get("window") or ""
                return window_manager.restore_window(target)

            elif action == "resize_window":
                target = params.get("target") or params.get("window") or ""
                x = int(params.get("x", 100))
                y = int(params.get("y", 100))
                w = int(params.get("width", 1024))
                h = int(params.get("height", 768))
                return window_manager.resize_and_position(target, x, y, w, h)

            elif action == "close_window":
                target = params.get("target") or params.get("window") or ""
                force = bool(params.get("force", False))
                return window_manager.close_window(target, force=force)

            elif action == "mouse_move":
                return input_controller.move_mouse(int(params["x"]), int(params["y"]))

            elif action == "mouse_click":
                return input_controller.click(
                    x=params.get("x"),
                    y=params.get("y"),
                    button=params.get("button", "left"),
                    clicks=int(params.get("clicks", 1)),
                    target_window=params.get("target_window")
                )

            elif action == "mouse_scroll":
                return input_controller.scroll(
                    clicks=int(params.get("amount", -300)),
                    x=params.get("x"),
                    y=params.get("y")
                )

            elif action == "type_text":
                return input_controller.type_text(
                    text=str(params.get("text", "")),
                    target_window=params.get("target_window")
                )

            elif action == "press_key":
                return input_controller.press_key(
                    key=str(params.get("key", "")),
                    target_window=params.get("target_window")
                )

            elif action == "hotkey":
                keys = params.get("keys") or [params.get("key", "")]
                return input_controller.hotkey(keys, target_window=params.get("target_window"))

            elif action == "screenshot":
                target = params.get("target") or params.get("target_window")
                return screenshot_service.capture(target_window=target)

            elif action == "read_clipboard":
                txt = clipboard_service.get_text()
                return {"success": True, "text": txt}

            elif action == "write_clipboard":
                ok = clipboard_service.set_text(str(params.get("text", "")))
                return {"success": ok}

            elif action == "inspect_ui":
                active = window_manager.get_active_window()
                hwnd = params.get("hwnd") or (active.hwnd if active else None)
                if not hwnd:
                    return {"success": False, "error": "No window to inspect."}
                return windows_ui_automation.inspect_window(hwnd)

            elif action == "ui_click":
                return windows_ui_automation.click_element(
                    query=params.get("query", ""),
                    control_type=params.get("control_type"),
                    target_window=params.get("target_window")
                )

            elif action == "ui_type":
                return windows_ui_automation.set_text(
                    text=params.get("text", ""),
                    control_query=params.get("control_query"),
                    target_window=params.get("target_window")
                )

            elif action == "browser_open":
                return browser_manager.open_browser_window(
                    url=params.get("url"),
                    browser=params.get("browser", "chrome"),
                    profile_query=params.get("profile")
                )

            elif action == "browser_navigate":
                return browser_manager.navigate(
                    url=params.get("url", ""),
                    browser=params.get("browser", "chrome")
                )

            elif action == "browser_search":
                return browser_manager.search_web(
                    query=params.get("query", ""),
                    search_engine=params.get("engine", "google"),
                    browser=params.get("browser", "chrome")
                )

            elif action == "browser_click":
                return browser_manager.click_element(params.get("selector", ""))

            elif action == "browser_type":
                return browser_manager.type_text(params.get("selector", ""), params.get("text", ""))

            elif action == "browser_scroll":
                return browser_manager.scroll_page(
                    direction=params.get("direction", "down"),
                    amount=int(params.get("amount", 600))
                )

            elif action == "browser_read":
                return browser_manager.get_page_text()

            elif action == "browser_screenshot":
                return browser_manager.take_screenshot()

            else:
                return {"success": False, "error": f"Unhandled action type '{action}'"}

        except Exception as e:
            return {"success": False, "error": f"Action execution error: {str(e)}"}

    def execute_workflow(self, workflow_id: str, directive: str, steps: List[WorkflowStep]) -> WorkflowExecutionResult:
        """Runs a sequence of steps with safety pauses and progress updates."""
        if security_guard.is_emergency_stopped():
            return WorkflowExecutionResult(
                workflow_id=workflow_id,
                directive=directive,
                status="emergency_stopped",
                total_steps=len(steps),
                completed_steps=0,
                steps=steps,
                message="Workflow aborted: System in EMERGENCY STOP state."
            )

        completed_count = 0
        for s in steps:
            if security_guard.is_emergency_stopped():
                s.status = "cancelled"
                return WorkflowExecutionResult(
                    workflow_id=workflow_id,
                    directive=directive,
                    status="emergency_stopped",
                    total_steps=len(steps),
                    completed_steps=completed_count,
                    steps=steps,
                    message="Workflow aborted mid-execution: EMERGENCY STOP engaged."
                )
            s.status = "running"
            res = self.execute_single_action(s.action, s.params)
            s.result = res

            # Check if action requires user profile selection
            if res.get("status") == "AWAITING_PROFILE_SELECTION":
                s.status = "awaiting_user"
                return WorkflowExecutionResult(
                    workflow_id=workflow_id,
                    directive=directive,
                    status="paused_selection",
                    total_steps=len(steps),
                    completed_steps=completed_count,
                    steps=steps,
                    message="Workflow paused: Profile selection required.",
                    prompt_for_user=res.get("message")
                )

            # Check if action requires security confirmation
            if res.get("requires_confirmation"):
                s.status = "awaiting_user"
                return WorkflowExecutionResult(
                    workflow_id=workflow_id,
                    directive=directive,
                    status="paused_confirmation",
                    total_steps=len(steps),
                    completed_steps=completed_count,
                    steps=steps,
                    message="Workflow paused: User confirmation required for sensitive action.",
                    prompt_for_user=res.get("prompt")
                )

            if not res.get("success", True):
                s.status = "failed"
                s.error = res.get("error", "Action failed without error message.")
                return WorkflowExecutionResult(
                    workflow_id=workflow_id,
                    directive=directive,
                    status="failed",
                    total_steps=len(steps),
                    completed_steps=completed_count,
                    steps=steps,
                    message=f"Workflow failed at step {s.step_id} ({s.description}): {s.error}"
                )

            s.status = "completed"
            completed_count += 1
            time.sleep(0.1)

        return WorkflowExecutionResult(
            workflow_id=workflow_id,
            directive=directive,
            status="completed",
            total_steps=len(steps),
            completed_steps=completed_count,
            steps=steps,
            message=f"Workflow '{directive}' successfully completed ({completed_count}/{len(steps)} steps)."
        )

workflow_engine = WorkflowEngine()
