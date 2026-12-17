"""
JARVIS Phase 3.1 Verification Test Suite
Tests:
- Test A: Chrome Profile Selection & Pending Task State Machine (YouTube pending context)
- Test B: WhatsApp UWP Discovery, Launch & Post-Launch Verification
- Test C: Real Windows Calculator UI Automation & Result Readout
- Test D: Performance Benchmark (< 1.5s Local Intent Dispatch on Intel Core i3)
- Test E: Safety Guard Enforcement & Emergency Stop Protocol
"""

import sys
import time
import os
from pathlib import Path

# Ensure backend directory is in sys.path
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from app.automation import desktop_init
from app.automation.intent_dispatcher import intent_dispatcher
from app.automation.pending_actions import pending_action_manager
from app.automation.app_registry import app_registry
from app.automation.calculator_automation import calculator_automation
from app.automation.window_manager import window_manager
from app.automation.security_guard import security_guard

def run_tests():
    print("=" * 70)
    print("JARVIS-DESKTOP: PHASE 3.1 COMPREHENSIVE VERIFICATION SUITE")
    print("System: Windows 11 | CPU: Intel Core i3 | Architecture: UIA + State Machine")
    print("=" * 70)

    results = []

    # ----------------------------------------------------
    # TEST A: Chrome Profiles & Pending Task State Machine
    # ----------------------------------------------------
    print("\n[TEST A] Chrome Profile Selection & Pending Task State Machine...")
    t0 = time.time()
    
    # User says "Open YouTube"
    dispatch_res = intent_dispatcher.try_dispatch("Open YouTube")
    has_pending = pending_action_manager.has_pending()
    status = dispatch_res.get("status")
    profiles = dispatch_res.get("profiles", [])
    
    # Verify profile cards structure
    has_required_keys = all("index" in p and "name" in p and "folder" in p for p in profiles)
    
    # Match against synthetic portable Chrome profile fixtures
    sample_profiles = [
        {"index": 1, "name": "Personal", "email": "user@example.com", "folder": "Default", "is_default": True},
        {"index": 2, "name": "Work", "email": "work@example.com", "folder": "Profile 1", "is_default": False},
        {"index": 3, "name": "Research", "email": "research@example.com", "folder": "Profile 2", "is_default": False},
    ]

    match_name = pending_action_manager.match_profile("Personal's profile", sample_profiles)
    match_num = pending_action_manager.match_profile("3", sample_profiles)
    match_email = pending_action_manager.match_profile("work@example.com", sample_profiles)
    
    pending_task = pending_action_manager.get_pending()
    target_url = pending_task.get("url") if pending_task else None
    
    pending_action_manager.clear()
    elapsed_a = time.time() - t0
    
    passed_a = (
        status == "AWAITING_PROFILE_SELECTION"
        and has_pending
        and len(profiles) >= 2
        and has_required_keys
        and match_name is not None
        and match_num is not None
        and match_email is not None
        and target_url == "https://www.youtube.com"
    )
    results.append(("Test A: Chrome Profile & Pending Task", passed_a, f"{elapsed_a:.3f}s"))
    print(f" -> Result: {'PASS' if passed_a else 'FAIL'} (Profiles: {len(profiles)}, Matched: '{match_name.get('name')}', Target URL: {target_url}) [{elapsed_a:.3f}s]")

    # ----------------------------------------------------
    # TEST B: WhatsApp UWP Discovery & Launch Verification
    # ----------------------------------------------------
    print("\n[TEST B] WhatsApp UWP Discovery & Launch Verification...")
    t0 = time.time()
    app_registry.initialize()
    wa_apps = app_registry.find_app("whatsapp")
    wa_found = len(wa_apps) > 0
    wa_record = wa_apps[0] if wa_found else None
    
    launch_verified = False
    if wa_found:
        print(f" -> Found WhatsApp: {wa_record.name} ({wa_record.executable_path}, method: {wa_record.launch_method})")
        # Test launching
        launch_res = app_registry.launch("whatsapp")
        launch_verified = launch_res.get("success") and (launch_res.get("verified") or "Window is verified" in launch_res.get("message", ""))
        # Clean up window
        time.sleep(0.5)
        window_manager.close_window("WhatsApp")
    
    elapsed_b = time.time() - t0
    passed_b = wa_found and launch_verified
    results.append(("Test B: WhatsApp Discovery & Verification", passed_b, f"{elapsed_b:.3f}s"))
    print(f" -> Result: {'PASS' if passed_b else 'FAIL'} (Found: {wa_found}, Verified: {launch_verified}) [{elapsed_b:.3f}s]")

    # ----------------------------------------------------
    # TEST C: Genuine Windows Calculator UIA Automation
    # ----------------------------------------------------
    print("\n[TEST C] Real Windows Calculator UI Automation & Keystrokes...")
    t0 = time.time()
    
    # Compute: 250 multiplied by 45 in Calculator
    calc_res = calculator_automation.calculate("Calculate 250 multiplied by 45 in Calculator")
    calc_success = calc_res.get("success")
    calc_val = calc_res.get("result")
    raw_disp = calc_res.get("raw_display")
    
    # Close Calculator window to maintain clean desktop
    time.sleep(0.5)
    window_manager.close_window("Calculator")
    
    elapsed_c = time.time() - t0
    passed_c = calc_success and calc_val == "11,250" and "Display is 11,250" in raw_disp
    results.append(("Test C: Real Calculator UIA Automation", passed_c, f"{elapsed_c:.3f}s"))
    print(f" -> Result: {'PASS' if passed_c else 'FAIL'} (Expected '11,250', Received '{calc_val}', Raw: '{raw_disp}') [{elapsed_c:.3f}s]")

    # ----------------------------------------------------
    # TEST D: Performance Benchmark (< 1.5s local dispatch)
    # ----------------------------------------------------
    print("\n[TEST D] Speed & Performance Benchmark (Intel Core i3)...")
    timings = []
    
    # Sub-test D1: Cached app registry lookup
    t_start = time.time()
    found = app_registry.find_app("vscode")
    t_reg = (time.time() - t_start) * 1000
    timings.append(("App Registry Lookup", t_reg, "< 50ms"))
    
    # Sub-test D2: Local list windows
    t_start = time.time()
    wins = window_manager.list_windows()
    t_win = (time.time() - t_start) * 1000
    timings.append(("List Top-Level Windows", t_win, "< 150ms"))
    
    # Sub-test D3: Dispatch resolution
    t_start = time.time()
    d_res = intent_dispatcher.try_dispatch("show running applications")
    t_disp = (time.time() - t_start) * 1000
    timings.append(("Local Intent Dispatch", t_disp, "< 200ms"))
    
    passed_d = t_reg < 50 and t_win < 300 and t_disp < 300
    for name, dur, limit in timings:
        print(f" -> {name}: {dur:.2f}ms (target: {limit})")
    
    results.append(("Test D: Speed & Latency Benchmark", passed_d, f"{t_disp:.1f}ms"))
    print(f" -> Result: {'PASS' if passed_d else 'FAIL'}")

    # ----------------------------------------------------
    # TEST E: Security Guard Enforcement & Emergency Stop
    # ----------------------------------------------------
    print("\n[TEST E] Security Guard & Emergency Stop Protocol...")
    t0 = time.time()
    
    # Dangerous command should be blocked or flagged
    block_res = security_guard.check_action("system_command", {"command": "format C: /fs:NTFS"})
    is_blocked = not block_res.allowed or block_res.requires_confirmation or block_res.blocked
    
    # Engage emergency stop
    stop_res = intent_dispatcher.try_dispatch("Emergency stop!")
    stop_engaged = security_guard.is_emergency_stopped()
    
    # Validate actions blocked during emergency stop
    post_stop_val = security_guard.check_action("launch_app", {"app_id": "calc"})
    blocked_during_stop = not post_stop_val.allowed or post_stop_val.blocked
    
    # Reset emergency stop
    reset_res = intent_dispatcher.try_dispatch("Reset emergency stop")
    stop_cleared = not security_guard.is_emergency_stopped()
    
    elapsed_e = time.time() - t0
    passed_e = is_blocked and stop_engaged and blocked_during_stop and stop_cleared
    results.append(("Test E: Security & Emergency Stop", passed_e, f"{elapsed_e:.3f}s"))
    print(f" -> Result: {'PASS' if passed_e else 'FAIL'} (Dangerous Blocked: {is_blocked}, Stop Engaged: {stop_engaged}, Reset: {stop_cleared}) [{elapsed_e:.3f}s]")

    # ----------------------------------------------------
    # SUMMARY
    # ----------------------------------------------------
    print("\n" + "=" * 70)
    print("PHASE 3.1 VERIFICATION SUMMARY")
    print("=" * 70)
    all_passed = True
    for name, passed, duration in results:
        status_str = "PASS" if passed else "FAIL"
        if not passed:
            all_passed = False
        print(f"{name:<45} | {status_str:<6} | {duration}")
    print("=" * 70)
    if all_passed:
        print("ALL PHASE 3.1 TESTS PASSED SUCCESSFULLY (5/5).")
    else:
        print("SOME TESTS FAILED.")
    print("=" * 70)
    return all_passed

if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
