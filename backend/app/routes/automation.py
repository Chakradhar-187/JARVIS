"""
JARVIS Desktop & Browser Automation Endpoints (Phase 3)
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Body
from pydantic import BaseModel, Field
from typing import List, Dict, Optional, Any

from ..automation.app_registry import app_registry
from ..automation.window_manager import window_manager
from ..automation.windows_ui_automation import windows_ui_automation
from ..automation.browser_manager import browser_manager
from ..automation.security_guard import security_guard
from ..automation.workflow_engine import workflow_engine, WorkflowStep
from ..automation.pending_actions import pending_action_manager
from ..security.gateway import security_gateway
from ..security.audit import audit_logger

from ..security.http_auth import require_control_token

router = APIRouter(
    prefix="/api/automation",
    tags=["Desktop & Browser Automation"],
    dependencies=[Depends(require_control_token)],
)

class LaunchAppRequest(BaseModel):
    app: str = Field(..., description="Application name, slug, or alias to launch")
    args: Optional[List[str]] = Field(default=None, description="Optional command-line arguments")

class WindowControlRequest(BaseModel):
    target: str = Field(..., description="Window title, handle (HWND), or process name")
    action: str = Field(..., description="focus | minimize | maximize | restore | resize | close")
    x: Optional[int] = 100
    y: Optional[int] = 100
    width: Optional[int] = 1024
    height: Optional[int] = 768
    force: Optional[bool] = False

class BrowserActionRequest(BaseModel):
    action: str = Field(..., description="open | navigate | search | click | type | scroll | read | screenshot | close")
    url: Optional[str] = None
    query: Optional[str] = None
    browser: Optional[str] = "chrome"
    profile: Optional[str] = None
    selector: Optional[str] = None
    text: Optional[str] = None
    direction: Optional[str] = "down"
    amount: Optional[int] = 600

class DesktopActionRequest(BaseModel):
    action: str = Field(..., description="Allowlisted desktop action name")
    params: Dict[str, Any] = Field(default_factory=dict)

class WorkflowStepModel(BaseModel):
    step_id: int
    action: str
    description: str
    params: Dict[str, Any] = Field(default_factory=dict)

class WorkflowRequest(BaseModel):
    workflow_id: str
    directive: str
    steps: List[WorkflowStepModel]

# ----------------- Application Detection & Management -----------------

@router.get("/apps")
async def list_installed_apps(refresh: bool = False):
    """Returns all dynamically discovered Windows applications with real-time running statuses."""
    if refresh:
        app_registry.initialize(force_refresh=True)
    apps = app_registry.get_all_apps(check_running=True)
    return {
        "total_apps": len(apps),
        "apps": [a.to_dict() for a in apps]
    }

@router.get("/apps/search")
async def search_apps(q: str = Query(..., min_length=1)):
    """Fuzzy searches installed applications by name, alias, or executable."""
    matches = app_registry.find_app(q)
    return {
        "query": q,
        "count": len(matches),
        "matches": [m.to_dict() for m in matches]
    }

@router.post("/apps/launch")
async def launch_app(request: LaunchAppRequest):
    """Launches an application dynamically."""
    res = workflow_engine.execute_single_action("launch_app", {"app": request.app, "args": request.args})
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error", "Action blocked by security policy."))
    if res.get("requires_confirmation"):
        return res
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Application launch failed."))
    return res

# ----------------- Window Management -----------------

@router.get("/windows")
async def list_windows():
    """Lists all active top-level application windows across the desktop."""
    windows = window_manager.list_windows()
    active = window_manager.get_active_window()
    return {
        "count": len(windows),
        "active_window": active.to_dict() if active else None,
        "windows": [w.to_dict() for w in windows]
    }

@router.post("/windows/control")
async def control_window(request: WindowControlRequest):
    """Executes focus, minimize, maximize, restore, resize, or close directives on a window."""
    action_map = {
        "focus": "focus_window",
        "minimize": "minimize_window",
        "maximize": "maximize_window",
        "restore": "restore_window",
        "resize": "resize_window",
        "close": "close_window",
    }
    action_name = action_map.get(request.action.lower())
    if not action_name:
        raise HTTPException(status_code=400, detail=f"Unsupported window action: {request.action}")

    params = {
        "target": request.target,
        "x": request.x,
        "y": request.y,
        "width": request.width,
        "height": request.height,
        "force": request.force,
    }
    res = workflow_engine.execute_single_action(action_name, params)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("error", "Window action blocked by security policy."))
    if res.get("requires_confirmation"):
        return res
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Window control failed."))
    return res

# ----------------- Browser Management & Profiles -----------------

@router.get("/browsers")
async def list_browsers(refresh: bool = False):
    """Detects all installed browsers (Chrome, Edge, Brave, Firefox) and their available user profiles."""
    browsers = browser_manager.detect_browsers(force_refresh=refresh)
    return {
        "browsers": {k: b.to_dict() for k, b in browsers.items()}
    }

@router.post("/browser/action")
async def execute_browser_action(request: BrowserActionRequest):
    """Dispatches web navigation, tab management, web search, or profile-based browser actions."""
    action_type = f"browser_{request.action.lower()}"
    params = {
        "url": request.url,
        "query": request.query,
        "browser": request.browser,
        "profile": request.profile,
        "selector": request.selector,
        "text": request.text,
        "direction": request.direction,
        "amount": request.amount,
    }
    res = workflow_engine.execute_single_action(action_type, params)
    return res

# ----------------- Desktop & UI Automation -----------------

@router.post("/desktop/action")
async def execute_desktop_action(request: DesktopActionRequest):
    """Executes an allowlisted desktop input, UI Automation, clipboard, or screenshot directive."""
    res = workflow_engine.execute_single_action(request.action, request.params)
    return res

# ----------------- Workflow Engine & Emergency Stop -----------------

@router.post("/workflow")
async def execute_workflow(request: WorkflowRequest):
    """Executes a multi-step ordered automation sequence."""
    steps = [
        WorkflowStep(
            step_id=s.step_id,
            action=s.action,
            description=s.description,
            params=s.params
        ) for s in request.steps
    ]
    res = workflow_engine.execute_workflow(request.workflow_id, request.directive, steps)
    return res.to_dict()

@router.post("/emergency-stop")
async def trigger_emergency_stop():
    """Immediately halts all active automations, closes browser contexts, and cancels approvals."""
    res = security_gateway.emergency_stop(source="rest_api")
    pending_action_manager.clear()
    try:
        browser_manager.close()
    except Exception:
        pass
    return res

@router.post("/reset-emergency-stop")
async def reset_emergency_stop():
    """Resets the emergency stop state so new automations can be approved."""
    return security_gateway.reset_emergency_stop(source="rest_api")


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(..., description="approve | deny")
    always: bool = False


@router.get("/approvals")
async def list_pending_approvals():
    """Return active non-expired security approvals and Emergency Stop state."""
    return {
        "emergency_stop_active": security_gateway.is_emergency_stopped(),
        "approvals": security_gateway.list_pending_approvals(),
    }


@router.post("/approvals/{approval_id}/decide")
async def decide_approval(approval_id: str, request: ApprovalDecisionRequest):
    """Approve or deny a pending action token bound by action fingerprint and TTL."""
    res = security_gateway.decide_and_execute(
        approval_id,
        request.decision,
        always=request.always,
        source="rest_api",
    )
    pending_action_manager.clear_if_approval(approval_id)
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("reason") or res.get("speech_response") or "Blocked")
    return res


@router.get("/security/audit")
async def get_security_audit(limit: int = Query(50, ge=1, le=200)):
    """Return sanitized security audit trail + hash chain integrity status."""
    valid, broken_id = audit_logger.verify_chain()
    return {
        "chain_valid": valid,
        "broken_row_id": broken_id,
        "total_events": audit_logger.count(),
        "events": audit_logger.list_recent(limit=limit),
    }


@router.get("/gmail/status")
async def get_gmail_status():
    """Return non-secret Gmail OAuth authorization state."""
    from ..automation.gmail_service import gmail_service
    return gmail_service.get_auth_status()


@router.post("/gmail/reauth")
async def reauthorize_gmail():
    """Trigger interactive browser OAuth re-consent for Gmail API."""
    from ..automation.gmail_service import gmail_service
    import asyncio
    return await asyncio.to_thread(gmail_service.reauthorize, 120)
