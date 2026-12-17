import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.automation.security_guard import security_guard
from app.automation.workflow_engine import workflow_engine, WorkflowStep

def test():
    # 1. Test Security Guard Allowlist
    allowed = security_guard.check_action("launch_app", {"app": "notepad"})
    assert allowed.allowed and not allowed.blocked
    print("Security Guard allowlist test: PASSED")

    # 2. Test High-risk interception (e.g. file deletion or payment)
    risky = security_guard.check_action("type_text", {"text": "rmdir /s /q important_folder"})
    assert risky.blocked
    print("Security Guard destructive command block test: PASSED")

    confirm = security_guard.check_action("type_text", {"text": "confirm payment for order 123"})
    assert confirm.requires_confirmation
    print(f"Security Guard confirmation interception test: PASSED (Prompt: {confirm.confirmation_prompt[:60]}...)")

    # 3. Test Emergency Stop
    security_guard.emergency_stop()
    assert security_guard.is_emergency_stopped()
    blocked_by_stop = security_guard.check_action("launch_app", {"app": "notepad"})
    assert blocked_by_stop.blocked
    print("Security Guard emergency stop test: PASSED")
    security_guard.reset_emergency_stop()

    # 4. Test Single Action execution via Workflow Engine
    res = workflow_engine.execute_single_action("read_clipboard", {})
    assert res.get("success")
    print(f"Workflow Engine single action execution: PASSED (Clipboard read: {res.get('text')[:30]}...)")

if __name__ == "__main__":
    test()
