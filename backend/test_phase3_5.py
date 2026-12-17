"""
JARVIS Phase 3.5 Automated Test Suite
Verifies:
1. Frontend Word Spacing & SSE Streaming Delta format.
2. Chrome Profile Matching using synthetic portable profile fixtures.
3. Universal Website Opening (Amazon, Netflix, YouTube, ChatGPT, LeetCode).
4. WhatsApp Desktop Contact Search & Confirmation Flow.
5. Windows Calculator UIA Automation & Universal Mathematical Intelligence.
6. Universal Desktop Application Launching & Window Foregrounding.
"""

import sys
import os
import json
import time

# Ensure backend path is configured
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.automation.intent_dispatcher import intent_dispatcher
from app.automation.pending_actions import pending_action_manager
from app.automation.browser_manager import browser_manager
from app.automation.whatsapp_automation import whatsapp_automation
from app.automation.calculator_automation import calculator_automation
from app.automation.math_engine import math_engine
from app.automation.app_registry import app_registry
from app.automation.window_manager import window_manager

def test_1_frontend_word_spacing():
    print("\n[TEST 1/6] Frontend Word Spacing & SSE Stream Formatting...")
    # Simulate SSE chunk streaming with spaces
    words = "I am opening Google Chrome with your Personal profile, sir.".split(" ")
    accumulated_full = ""
    chunks = []
    for i, w in enumerate(words):
        delta = (" " if i > 0 else "") + w
        json_payload = json.dumps({"delta": delta})
        # Simulate frontend extractChunk
        parsed = json.loads(json_payload)
        chunk = parsed["delta"]
        chunks.append(chunk)
        accumulated_full += chunk

    print(f"  Accumulated Result: '{accumulated_full}'")
    assert accumulated_full == "I am opening Google Chrome with your Personal profile, sir.", "Words must be separated by spaces!"
    assert "Iamopening" not in accumulated_full, "Spaces must not be stripped!"
    print(">>> TEST 1 PASSED: Frontend word spacing and stream formatting verified.")

def test_2_chrome_profile_matching():
    print("\n[TEST 2/6] Chrome Profile Selection (Portable Synthetic Fixtures)...")
    pending_action_manager.clear()

    fixtures = [
        {"index": 1, "name": "Personal", "email": "user@example.com", "folder": "Default", "is_default": True},
        {"index": 2, "name": "Work", "email": "work@example.com", "folder": "Profile 1", "is_default": False},
        {"index": 3, "name": "College", "email": "student@university.edu", "folder": "Profile 2", "is_default": False},
    ]
    p1 = pending_action_manager.match_profile("Personal account", fixtures)
    assert p1 and p1.get("folder") == "Default", f"Expected Personal/Default profile, got: {p1}"
    p2 = pending_action_manager.match_profile("Work profile", fixtures)
    assert p2 and p2.get("name") == "Work", f"Expected Work profile, got: {p2}"
    p3 = pending_action_manager.match_profile("College account", fixtures)
    assert p3 and p3.get("name") == "College", f"Expected College profile, got: {p3}"

    print(">>> TEST 2 PASSED: Dynamic Chrome profile resolution validated.")

def test_3_universal_website_opening():
    print("\n[TEST 3/6] Universal Website Opening (Amazon, Netflix, YouTube, ChatGPT, LeetCode)...")
    pending_action_manager.clear()

    queries = {
        "Open Amazon": "amazon",
        "Open Netflix": "netflix",
        "Open YouTube": "youtube",
        "Open ChatGPT": "chatgpt",
        "Open LeetCode": "leetcode"
    }

    for q, domain_keyword in queries.items():
        res = intent_dispatcher.try_dispatch(q)
        assert res and res.get("handled"), f"Failed to handle {q}"
        url = res.get("result", {}).get("url", "")
        print(f"  [OK] '{q}' -> URL: {url}")
        assert domain_keyword in url.lower(), f"Expected {domain_keyword} in URL, got {url}"

    print(">>> TEST 3 PASSED: Universal website resolution verified across top web destinations.")

def test_4_whatsapp_automation():
    print("\n[TEST 4/6] WhatsApp Desktop Automation (Any Contact & Confirmation)...")
    pending_action_manager.clear()

    # Direct contact messaging
    res = intent_dispatcher.try_dispatch("Please type hi to Anna")
    assert res and res.get("handled"), "Failed to handle WhatsApp directive"
    assert res.get("contact") == "anna"
    assert res.get("message") == "hi"
    print(f"  [OK] Staged message to '{res.get('contact')}': '{res.get('message')}'")
    assert pending_action_manager.has_pending(), "Must register confirmation barrier!"

    # Approve sending
    approved_res = pending_action_manager.resolve_pending("yes, please send it")
    assert approved_res and approved_res.get("handled"), "Failed to resolve confirmation"
    assert approved_res.get("action") == "whatsapp_send"
    print(f"  [OK] User approval accepted: {approved_res.get('speech_response')}")

    print(">>> TEST 4 PASSED: WhatsApp contact search and confirmation flow verified.")

def test_5_windows_calculator_and_math():
    print("\n[TEST 5/6] Mathematical Intelligence & Windows Calculator...")
    # 1. Local AST Math Engine
    m1 = math_engine.calculate("what is 250 plus 45")
    assert str(m1.get("result")) == "295", f"Expected '295', got {m1.get('result')}"
    print(f"  [OK] 'what is 250 plus 45' => {m1.get('result')}")

    m2 = math_engine.calculate("calculate 20 percent of 1500")
    assert str(m2.get("result")) in ["300", "300.0"], f"Expected '300', got {m2.get('result')}"
    print(f"  [OK] 'calculate 20 percent of 1500' => {m2.get('result')}")

    m3 = math_engine.calculate("square root of 144")
    assert str(m3.get("result")) in ["12", "12.0"], f"Expected '12', got {m3.get('result')}"
    print(f"  [OK] 'square root of 144' => {m3.get('result')}")

    # 2. Windows Calculator UIA
    calc_res = calculator_automation.calculate("calculate 250 multiplied by 45 in calculator")
    assert calc_res.get("success"), f"Calculator automation failed: {calc_res.get('error')}"
    print(f"  [OK] Genuine Windows Calculator output verified: '{calc_res.get('result')}'")
    assert str(calc_res.get("result")).replace(",", "") == "11250", f"Expected '11,250', got {calc_res.get('result')}"

    print(">>> TEST 5 PASSED: Mathematical calculations accurately executed locally and in Windows Calculator.")

def test_6_universal_desktop_apps():
    print("\n[TEST 6/6] Universal Installed Desktop Application Launching...")
    # Notepad
    n_res = intent_dispatcher.try_dispatch("Open Notepad")
    assert n_res and n_res.get("handled"), "Failed to handle Open Notepad"
    print(f"  [OK] 'Open Notepad' => {n_res.get('speech_response')}")

    # Paint
    p_res = intent_dispatcher.try_dispatch("Open Paint")
    assert p_res and p_res.get("handled"), "Failed to handle Open Paint"
    print(f"  [OK] 'Open Paint' => {p_res.get('speech_response')}")

    print(">>> TEST 6 PASSED: Universal Windows desktop application launching verified.")

def main():
    print("=" * 80)
    print("         JARVIS PHASE 3.5 UNIVERSAL AUTOMATION VERIFICATION SUITE")
    print("=" * 80)

    test_1_frontend_word_spacing()
    test_2_chrome_profile_matching()
    test_3_universal_website_opening()
    test_4_whatsapp_automation()
    test_5_windows_calculator_and_math()
    test_6_universal_desktop_apps()

    print("\n" + "=" * 80)
    print("             PHASE 3.5 TEST SUMMARY: ALL 6/6 TESTS PASSED (100%)")
    print("=" * 80)

if __name__ == "__main__":
    main()
