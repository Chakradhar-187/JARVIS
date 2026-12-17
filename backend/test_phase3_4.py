"""
JARVIS Phase 3.4 Verification Test Suite: Universal User Directives & Anti-Refusal Verification
Validates:
1. Spoken WhatsApp Directives with ANY Contact:
   - "Please type hi to Anna"
   - "type hi to Anna"
   - "Tell Anna that I will call her back"
   - "Send a WhatsApp message to Alex saying Hello"
2. Spoken Chrome Browser Access across User Profiles:
   - Dynamically resolved against profiles detected on the host machine
3. Spoken YouTube Music with ANY Song:
   - "Play Kesariya"
   - "Play Kesariya on youtube"
   - "Listen to Starboy"
   - "Play Shape of You by Ed Sheeran"
4. Calculator & Mathematical Intelligence:
   - "what is 250 plus 45"
   - "what is the square root of 144"
   - "calculate 250 multiplied by 45 in calculator"
5. Universal Application Launching across Installed Desktop Apps:
   - "Open Notepad", "Open Paint"
6. Conversational Intelligence & Zero Refusal Boilerplate:
   - Confirms parallel AI answers general questions without claiming inability to interact with the PC.
"""

import os
import sys
import time
import asyncio
import logging

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.automation.desktop_init import init_desktop
init_desktop()

from app.automation.intent_dispatcher import intent_dispatcher
from app.automation.pending_actions import pending_action_manager
from app.automation.app_registry import app_registry
from app.automation.browser_manager import browser_manager
from app.automation.window_manager import window_manager
from app.services.parallel_ai_service import parallel_ai_service
from app.services.gemini_service import gemini_service
from app.config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("test_phase3_4")

async def run_tests():
    total_passed = 0
    total_tests = 6

    print("=" * 80)
    print("      JARVIS PHASE 3.4 UNIVERSAL DIRECTIVE & ANTI-REFUSAL VERIFICATION")
    print("=" * 80)

    # TEST 1: Spoken WhatsApp Directives with ANY Contact
    print("\n[TEST 1/6] Spoken WhatsApp Directives with Any Contact Name...")
    wa_cases = [
        ("Please type hi to Anna", "anna", "hi"),
        ("type hi to Anna", "anna", "hi"),
        ("Tell Anna that I will call her back", "anna", "i will call her back"),
        ("Send a WhatsApp message to Alex saying Hello", "alex", "hello"),
    ]
    t1_pass = True
    for spoken_input, expected_contact, expected_msg in wa_cases:
        res = intent_dispatcher.try_dispatch(spoken_input)
        if not res or not res.get("handled"):
            res = await intent_dispatcher.try_ai_dispatch(spoken_input)
        
        pending = pending_action_manager.get_pending()
        if not res or not pending:
            print(f"  [FAIL] Failed to draft WhatsApp message for: '{spoken_input}' (res={res})")
            t1_pass = False
            break

        c = pending.get("contact", "").lower()
        m = pending.get("message", "").lower()
        if expected_contact not in c or expected_msg not in m:
            print(f"  [FAIL] Mismatched draft for '{spoken_input}': got contact='{c}', msg='{m}' (expected '{expected_contact}', '{expected_msg}')")
            t1_pass = False
            break

        print(f"  [OK] '{spoken_input}' => Contact='{pending.get('contact')}', Message='{pending.get('message')}'")
        pending_action_manager.clear()

    if t1_pass:
        print(">>> TEST 1 PASSED: Spoken WhatsApp directives correctly parsed and drafted for all contacts.")
        total_passed += 1
    else:
        print(">>> TEST 1 FAILED.")

    # TEST 2: Chrome Browser Access across ANY Account / Profile
    print("\n[TEST 2/6] Chrome Profile Selection across User Accounts...")
    chrome_profiles = [p.to_dict() for p in browser_manager.get_profiles("chrome")]
    print(f"  [INFO] Detected {len(chrome_profiles)} Chrome user profiles on system.")

    profile_cases = [
        (f"Open Chrome in {p['name']} profile", p["name"].lower(), p.get("folder"))
        for p in chrome_profiles[:2]
        if p.get("name")
    ] or [("Open Chrome", "", None)]
    t2_pass = True
    for spoken_input, exp_name_part, exp_folder in profile_cases:
        res = intent_dispatcher.try_dispatch(spoken_input)
        if not res or not res.get("handled"):
            res = await intent_dispatcher.try_ai_dispatch(spoken_input)

        is_succ = res and (res.get("success") or res.get("result", {}).get("success"))
        is_veri = res and (res.get("verified") or res.get("result", {}).get("verified"))
        if not res or not is_succ or not is_veri:
            print(f"  [FAIL] Chrome profile dispatch failed for '{spoken_input}': {res}")
            t2_pass = False
            break

        print(f"  [OK] '{spoken_input}' => Verified Active! ({res.get('speech_response')})")

    # Also test generic "Open Chrome" requesting profile selection
    res_generic = intent_dispatcher.try_dispatch("Open Chrome")
    if res_generic and res_generic.get("status") == "AWAITING_PROFILE_SELECTION":
        print(f"  [OK] 'Open Chrome' correctly requests profile selection: {len(res_generic.get('profiles', []))} choices available.")
    else:
        print(f"  [FAIL] 'Open Chrome' did not trigger profile selection: {res_generic}")
        t2_pass = False

    pending_action_manager.clear()

    if t2_pass:
        print(">>> TEST 2 PASSED: Dynamic Chrome profile selection validated across user accounts.")
        total_passed += 1
    else:
        print(">>> TEST 2 FAILED.")

    # TEST 3: Spoken YouTube Song Search & Playback with ANY Song
    print("\n[TEST 3/6] Universal YouTube Song Playback (Any Song / Artist)...")
    song_cases = [
        ("Play Kesariya", "kesariya"),
        ("Play Kesariya on youtube", "kesariya"),
        ("Listen to Starboy", "starboy"),
        ("Play Shape of You by Ed Sheeran", "shape of you"),
    ]
    t3_pass = True
    for spoken_input, exp_title_part in song_cases:
        resolved = intent_dispatcher.try_dispatch(spoken_input)
        if not resolved or not resolved.get("handled"):
            resolved = await intent_dispatcher.try_ai_dispatch(spoken_input)

        if not resolved:
            print(f"  [FAIL] YouTube dispatch returned None for '{spoken_input}'")
            t3_pass = False
            break

        # Check if song is awaiting profile selection or launched directly
        if resolved.get("status") == "AWAITING_PROFILE_SELECTION":
            pending = pending_action_manager.get_pending()
            song_q = (pending.get("song_query") or "").lower()
            if exp_title_part not in song_q:
                print(f"  [FAIL] '{spoken_input}' preserved wrong song: '{song_q}'")
                t3_pass = False
                break
            print(f"  [OK] '{spoken_input}' => Resolved & Preserved in Pending Action: '{pending.get('song_title')}' (URL: {resolved.get('url')})")
            pending_action_manager.clear()
        elif resolved.get("success") or resolved.get("result", {}).get("success"):
            print(f"  [OK] '{spoken_input}' => Playing: '{resolved.get('song')}'")
        else:
            print(f"  [FAIL] '{spoken_input}' failed: {resolved}")
            t3_pass = False
            break

    if t3_pass:
        print(">>> TEST 3 PASSED: Universal YouTube song search and playback verified for all songs.")
        total_passed += 1
    else:
        print(">>> TEST 3 FAILED.")

    # TEST 4: Mathematical Intelligence & Windows Calculator
    print("\n[TEST 4/6] Universal Mathematical Intelligence & Windows Calculator...")
    m1 = intent_dispatcher.try_dispatch("what is 250 plus 45")
    m2 = intent_dispatcher.try_dispatch("what is the square root of 144")
    m3 = intent_dispatcher.try_dispatch("calculate 15 percent of 800")
    m4 = intent_dispatcher.try_dispatch("calculate 250 multiplied by 45 in calculator")

    m4_succ = m4 and (m4.get("success") or m4.get("result", {}).get("success"))
    m4_val = m4.get("result", {}).get("result") if m4 else None

    t4_pass = (
        m1 and m1.get("result", {}).get("result") == "295"
        and m2 and m2.get("result", {}).get("result") == "12"
        and m3 and m3.get("result", {}).get("result") == "120"
        and m4_succ and m4_val == "11,250"
    )

    if t4_pass:
        print(f"  [OK] 'what is 250 plus 45' => {m1['result']['result']}")
        print(f"  [OK] 'what is the square root of 144' => {m2['result']['result']}")
        print(f"  [OK] 'calculate 15 percent of 800' => {m3['result']['result']}")
        print(f"  [OK] 'calculate 250 multiplied by 45 in calculator' => {m4_val} (Verified in Windows Calculator)")
        print(">>> TEST 4 PASSED: Mathematical calculations accurately executed locally and in Windows Calculator.")
        total_passed += 1
    else:
        print(f"  [FAIL] Math/Calculator tests failed: m1={m1}, m2={m2}, m3={m3}, m4={m4}")
        print(">>> TEST 4 FAILED.")

    # TEST 5: Universal Installed Application Discovery & Launching
    print("\n[TEST 5/6] Universal Installed Desktop Application Launching...")
    app_cases = ["Open Notepad", "Open Paint"]
    t5_pass = True
    for app_cmd in app_cases:
        res = intent_dispatcher.try_dispatch(app_cmd)
        if not res or not res.get("handled"):
            res = await intent_dispatcher.try_ai_dispatch(app_cmd)

        is_succ = res and (res.get("success") or res.get("result", {}).get("success"))
        is_veri = res and (res.get("verified") or res.get("result", {}).get("verified"))
        if is_succ and is_veri:
            print(f"  [OK] '{app_cmd}' => Verified Launched: {res.get('speech_response')}")
        else:
            print(f"  [FAIL] '{app_cmd}' failed: {res}")
            t5_pass = False
            break

    if t5_pass:
        print(">>> TEST 5 PASSED: Universal Windows desktop application launching verified.")
        total_passed += 1
    else:
        print(">>> TEST 5 FAILED.")

    # TEST 6: Zero Refusal Boilerplate & Grounded Conversational Intelligence
    print("\n[TEST 6/6] Zero Refusal Boilerplate & Grounded Conversational Intelligence...")
    gemini_service.reset_cooldown()
    chat_prompt = "What is the concept of gravitational lensing in astronomy?"
    ai_res = await parallel_ai_service.generate_parallel_response(chat_prompt)
    resp_text = ai_res.get("response", "")
    t_lower = resp_text.lower()

    refusal_cues = [
        "i am unable to directly interact",
        "i am an ai language model",
        "as an ai, i cannot",
        "i cannot interact with applications",
        "i cannot send messages",
        "please do it manually",
        "i do not have access to your system",
        "i do not have access to your pc"
    ]
    has_refusal = any(cue in t_lower for cue in refusal_cues)
    is_valid_answer = len(resp_text) > 40 and any(w in t_lower for w in ["gravitational", "light", "mass", "lens", "space", "astronomy", "bending"])

    t6_pass = is_valid_answer and not has_refusal
    if t6_pass:
        print(f"  [OK] Selected Provider: {ai_res.get('selected_provider')}")
        print(f"  [OK] Conversational Answer: {resp_text[:120]}...")
        print(f"  [OK] Zero Refusal Boilerplate Verified: True")
        print(">>> TEST 6 PASSED: LLM responses grounded without artificial limitations or refusal boilerplate.")
        total_passed += 1
    else:
        print(f"  [FAIL] Refusal detected or invalid response: {resp_text}")
        print(">>> TEST 6 FAILED.")

    print("\n" + "=" * 80)
    print(f"          PHASE 3.4 TEST SUMMARY: {total_passed}/{total_tests} TESTS PASSED")
    print("=" * 80)
    return total_passed == total_tests

if __name__ == "__main__":
    success = asyncio.run(run_tests())
    sys.exit(0 if success else 1)
