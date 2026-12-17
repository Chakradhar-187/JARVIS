"""
JARVIS Universal Automation Package (Phase 3)
"""

from .desktop_init import init_desktop
from .app_registry import app_registry, AppRecord
from .window_manager import window_manager, WindowInfo
from .windows_ui_automation import windows_ui_automation
from .input_controller import input_controller
from .clipboard_service import clipboard_service
from .screenshot_service import screenshot_service
from .browser_manager import browser_manager, BrowserInfo, BrowserProfile
from .security_guard import security_guard, SecurityCheckResult
from .workflow_engine import workflow_engine, WorkflowStep, WorkflowExecutionResult

__all__ = [
    "init_desktop",
    "app_registry",
    "AppRecord",
    "window_manager",
    "WindowInfo",
    "windows_ui_automation",
    "input_controller",
    "clipboard_service",
    "screenshot_service",
    "browser_manager",
    "BrowserInfo",
    "BrowserProfile",
    "security_guard",
    "SecurityCheckResult",
    "workflow_engine",
    "WorkflowStep",
    "WorkflowExecutionResult",
]
