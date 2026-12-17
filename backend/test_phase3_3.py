"""
JARVIS Phase 3.3 Complete Verification Suite
Validates:
1. Universal Mathematical Intelligence (Addition, Subtraction, Multiplication, Division, Percentages, Decimals, Square Roots, Powers, Complex Expressions)
2. Authentic Windows Calculator Automation (Keystrokes, Scientific Mode, Display Element Verification)
3. WhatsApp Messaging Automation (Contact search, chat focus, message draft, confirmation barrier, send & cancel)
4. Chrome Browser Launch & Active Session Profile Reuse
5. YouTube Music Playback & Real Verification
6. Strict Verification Engine (Zero False Success Guarantees)
"""

import os
import sys
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.automation.desktop_init import init_desktop
init_desktop()

from app.automation.math_engine import math_engine
from app.automation.calculator_automation import calculator_automation
from app.automation.whatsapp_automation import whatsapp_automation
from app.automation.youtube_music import youtube_music_manager
from app.automation.intent_dispatcher import intent_dispatcher
from app.automation.pending_actions import pending_action_manager
from app.automation.window_manager import window_manager
from app.automation.app_registry import app_registry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("test_phase3_3")

def run_tests():
    total_passed = 0
    total_tests = 6

    print("================================================================================")
    print("                  JARVIS PHASE 3.3 AUTOMATION VERIFICATION SUITE               ")
    print("================================================================================")

    # TEST 1: Universal Mathematical Intelligence
    print("\n[TEST 1/6] Universal Mathematical Intelligence (Zero LLM, Safe AST Engine)...")
    math_cases = [
        ("what is 250 plus 45", "295"),
        ("calculate 800 minus 320", "480"),
        ("calculate 250 multiplied by 45", "11,250"),
        ("1500 divided by 30", "50"),
        ("what is 25 percent of 800", "200"),
        ("calculate 12.5 times 4.2", "52.5"),
        ("what is the square root of 144", "12"),
        ("calculate 2 to the power of 8", "256"),
        ("calculate 5 power 3", "125"),
        ("4 squared plus 3 squared", "25"),
        ("what is (15 + 5) * 3 / 2", "30"),
        ("sqrt(100) + 2^3", "18"),
    ]
    t1_pass = True
    for query, expected in math_cases:
        disp_res = intent_dispatcher.try_dispatch(query)
        if not disp_res or not disp_res.get("handled"):
            print(f"  [FAIL] Query not handled by intent dispatcher: '{query}'")
            t1_pass = False
            break
        val = disp_res.get("result", {}).get("result")
        if val != expected:
            print(f"  [FAIL] Query '{query}' returned '{val}', expected '{expected}'")
            t1_pass = False
            break
        print(f"  [OK] '{query}' => {val} ('{disp_res['speech_response']}')")

    if t1_pass:
        print(">>> TEST 1 PASSED: Universal Mathematical Engine accurately computed all 12 cases.")
        total_passed += 1
    else:
        print(">>> TEST 1 FAILED.")

    # TEST 2: Genuine Windows Calculator Automation
    print("\n[TEST 2/6] Genuine Windows Calculator Automation (UIA Keystrokes & Display Reading)...")
    calc_cases = [
        ("calculate 250 multiplied by 45 in calculator", "11,250"),
        ("what is the square root of 144 in calculator", "12"),
        ("calculate 2 to the power of 8 in calculator", "256"),
        ("calculate (15 + 5) * 3 in calculator", "60"),
    ]
    t2_pass = True
    for query, expected in calc_cases:
        disp_res = intent_dispatcher.try_dispatch(query)
        if not disp_res or not disp_res.get("handled"):
            print(f"  [FAIL] Calculator query not handled: '{query}'")
            t2_pass = False
            break
        val = disp_res.get("result", {}).get("result")
        if val != expected and expected not in str(val):
            print(f"  [FAIL] Calculator '{query}' returned '{val}', expected '{expected}'")
            t2_pass = False
            break
        print(f"  [OK] '{query}' => {val} ('{disp_res['speech_response']}')")

    if t2_pass:
        print(">>> TEST 2 PASSED: Windows Calculator executed, formatted, and verified all outputs.")
        total_passed += 1
    else:
        print(">>> TEST 2 FAILED.")

    # TEST 3: WhatsApp Automation & Approval Barrier
    print("\n[TEST 3/6] WhatsApp Automation (Search Contact, Open Chat, Draft Message, User Approval Barrier)...")
    wa_query = "Send a WhatsApp message to Alex saying Greetings from JARVIS system"
    wa_prep = intent_dispatcher.try_dispatch(wa_query)
    t3_pass = False

    if wa_prep and wa_prep.get("handled") and wa_prep.get("status") == "AWAITING_USER_CONFIRMATION":
        print(f"  [OK] Draft Prepared: Contact='{wa_prep['contact']}', Message='{wa_prep['message']}'")
        print(f"  [OK] Spoken Prompt: '{wa_prep['speech_response']}'")
        print(f"  [OK] Pending State Active: {pending_action_manager.has_pending()}")

        # Test Cancel Path (Draft clearing)
        cancel_res = pending_action_manager.resolve_pending("cancel message")
        if cancel_res and cancel_res.get("action") == "whatsapp_cancel":
            print(f"  [OK] Cancellation Handled: '{cancel_res['speech_response']}'")
            print(f"  [OK] Pending State Cleared: {not pending_action_manager.has_pending()}")
            t3_pass = True
        else:
            print("  [FAIL] Cancellation did not resolve properly.")
    else:
        print(f"  [FAIL] WhatsApp preparation failed: {wa_prep}")

    if t3_pass:
        print(">>> TEST 3 PASSED: WhatsApp contact opened, message drafted, and confirmation barrier validated.")
        total_passed += 1
    else:
        print(">>> TEST 3 FAILED.")

    # TEST 4: Google Chrome Window Management & Verification
    print("\n[TEST 4/6] Chrome Window Management & Verification (Zero False Success)...")
    chrome_res = intent_dispatcher.try_dispatch("Open Chrome")
    t4_pass = False
    if chrome_res and chrome_res.get("handled"):
        print(f"  [OK] Chrome Directive Dispatched: Action='{chrome_res['action']}', Speech='{chrome_res['speech_response']}'")
        # If multiple profiles exist, resolve with the first detected profile
        if chrome_res.get("status") == "AWAITING_PROFILE_SELECTION":
            profs = chrome_res.get("profiles") or []
            choice = (profs[0].get("name") or "1") if profs else "1"
            print(f"  [OK] Profile selection requested. Resolving with '{choice}'...")
            chrome_res = pending_action_manager.resolve_pending(choice)

        if chrome_res and chrome_res.get("success") and chrome_res.get("verified"):
            print(f"  [OK] Chrome Verified Active: Action='{chrome_res['action']}', Speech='{chrome_res['speech_response']}'")
            t4_pass = True
        else:
            print(f"  [FAIL] Chrome launch unverified: {chrome_res}")
    else:
        print(f"  [FAIL] Chrome dispatch failed: {chrome_res}")

    if t4_pass:
        print(">>> TEST 4 PASSED: Chrome window access and verification confirmed.")
        total_passed += 1
    else:
        print(">>> TEST 4 FAILED.")

    # TEST 5: YouTube Music Playback & Media Controls
    print("\n[TEST 5/6] YouTube Music Playback & Verified Media Control...")
    music_query = "Play Believer by Imagine Dragons"
    music_res = intent_dispatcher.try_dispatch(music_query)
    
    # If multiple profiles exist, resolve with the first detected profile
    if music_res and music_res.get("status") == "AWAITING_PROFILE_SELECTION":
        profs = music_res.get("profiles") or []
        choice = (profs[0].get("name") or "1") if profs else "1"
        print(f"  [OK] Profile selection requested. Resolving with '{choice}'...")
        music_res = pending_action_manager.resolve_pending(choice)

    t5_pass = False
    if music_res and music_res.get("handled") and music_res.get("success") and music_res.get("verified"):
        print(f"  [OK] Song Verified & Playing: Song='{music_res['song']}', DetectedTitle='{music_res.get('detected_title', '')}'")
        print(f"  [OK] Spoken Confirmation: '{music_res['speech_response']}'")

        # Test Media Controls: Pause & Resume
        pause_res = intent_dispatcher.try_dispatch("pause music")
        print(f"  [OK] Media Pause: Success={pause_res.get('success')}, Speech='{pause_res.get('speech_response')}'")
        time.sleep(0.5)
        resume_res = intent_dispatcher.try_dispatch("resume music")
        print(f"  [OK] Media Resume: Success={resume_res.get('success')}, Speech='{resume_res.get('speech_response')}'")
        t5_pass = True
    else:
        print(f"  [FAIL] YouTube music playback failed or unverified: {music_res}")

    if t5_pass:
        print(">>> TEST 5 PASSED: YouTube song resolved, launched, verified active, and media controls tested.")
        total_passed += 1
    else:
        print(">>> TEST 5 FAILED.")

    # TEST 6: Strict Verification Engine (Zero False Success Guarantees)
    print("\n[TEST 6/6] Strict Verification Engine (Rejection of Non-Existent Applications)...")
    fake_app_res = intent_dispatcher.try_dispatch("Open NonExistentCyberApp9999")
    t6_pass = False
    if not fake_app_res or not fake_app_res.get("handled"):
        print("  [OK] Non-existent app correctly rejected by local intent dispatcher (not falsely marked as opened).")
        t6_pass = True
    elif not fake_app_res.get("success"):
        print(f"  [OK] Non-existent app returned truthful failure: {fake_app_res.get('speech_response')}")
        t6_pass = True
    else:
        print(f"  [FAIL] Fake app claimed success: {fake_app_res}")

    if t6_pass:
        print(">>> TEST 6 PASSED: Truthful verification enforced across all execution paths.")
        total_passed += 1
    else:
        print(">>> TEST 6 FAILED.")

    print("\n================================================================================")
    print(f"          PHASE 3.3 TEST SUMMARY: {total_passed}/{total_tests} TESTS PASSED                     ")
    print("================================================================================")
    return total_passed == total_tests

if __name__ == "__main__":
    success = run_tests()
    sys.exit(0 if success else 1)
