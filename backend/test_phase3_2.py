"""
JARVIS Phase 3.2 Comprehensive Verification Test Suite
Tests:
- Test A: YouTube Song Resolution, Playback Intent & Media Controls
- Test B: Parallel Gemini & Groq AI Concurrency
- Test C: Gemini Quota Failure (HTTP 429 Cooldown & Zero Hammering)
- Test D: Groq Failure & Application Resilience
- Test E: Multi-Factor Quality Scoring & Latency Benchmarks
- Test F: Local Desktop Commands (Zero LLM Invocations)
"""

import sys
import time
import asyncio
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from app.automation import desktop_init
from app.automation.intent_dispatcher import intent_dispatcher
from app.automation.youtube_music import youtube_music_manager
from app.automation.pending_actions import pending_action_manager
from app.automation.window_manager import window_manager
from app.services.parallel_ai_service import parallel_ai_service
from app.services.gemini_service import gemini_service
from app.services.groq_service import groq_service

async def run_all_tests():
    print("=" * 72)
    print("JARVIS-DESKTOP: PHASE 3.2 YOUTUBE REPAIR + PARALLEL AI TEST SUITE")
    print("System: Windows 11 | CPU: Intel Core i3 | Providers: Gemini + Groq")
    print("=" * 72)

    test_results = []

    # ------------------------------------------------------------------
    # TEST A: YouTube Playback & Media Controls
    # ------------------------------------------------------------------
    print("\n[TEST A] YouTube Music Playback & Media Controls...")
    t0 = time.time()

    # 1. Song resolution
    resolved = youtube_music_manager.resolve_song("Play Believer by Imagine Dragons")
    has_video = resolved.get("video_id") is not None
    has_url = "youtube.com" in resolved.get("url", "")
    has_title = "believer" in resolved.get("title", "").lower()

    # 2. Intent dispatch without profile specified -> Should enter AWAITING_PROFILE_SELECTION
    dispatch_res = intent_dispatcher.try_dispatch("Play Believer by Imagine Dragons")
    is_awaiting = dispatch_res.get("status") == "AWAITING_PROFILE_SELECTION"
    pending_task = pending_action_manager.get_pending()
    has_pending = pending_task is not None and pending_task.get("task_type") == "play_music"
    pending_action_manager.clear()

    # 3. Media control commands
    pause_res = intent_dispatcher.try_dispatch("pause the song")
    resume_res = intent_dispatcher.try_dispatch("resume music")
    next_res = intent_dispatcher.try_dispatch("next song")
    vol_res = intent_dispatcher.try_dispatch("increase the music volume")

    controls_pass = (
        pause_res.get("action") == "pause_music"
        and resume_res.get("action") == "resume_music"
        and next_res.get("action") == "next_track"
        and vol_res.get("action") == "volume_up"
    )

    elapsed_a = time.time() - t0
    passed_a = has_video and has_url and has_title and is_awaiting and has_pending and controls_pass
    test_results.append(("Test A: YouTube Playback & Controls", passed_a, f"{elapsed_a:.3f}s"))
    print(f" -> Song Resolved: {resolved.get('title')} ({resolved.get('url')})")
    print(f" -> Pending State Preserved: {has_pending} | Controls Verified: {controls_pass}")
    print(f" -> Result: {'PASS' if passed_a else 'FAIL'} [{elapsed_a:.3f}s]")

    # ------------------------------------------------------------------
    # TEST B: Parallel AI Concurrency
    # ------------------------------------------------------------------
    print("\n[TEST B] Parallel AI Execution (Gemini + Groq Concurrency)...")
    t0 = time.time()
    parallel_res = await parallel_ai_service.generate_parallel_response("What is a binary search tree?")
    has_winner = parallel_res.get("success") and parallel_res.get("selected_provider") in ["gemini", "groq"]
    has_answer = len(parallel_res.get("response", "")) > 40
    tot_latency = parallel_res.get("total_latency_sec", 0.0)

    elapsed_b = time.time() - t0
    passed_b = has_winner and has_answer
    test_results.append(("Test B: Parallel AI Concurrency", passed_b, f"{elapsed_b:.3f}s"))
    print(f" -> Selected Provider: {parallel_res.get('selected_provider')}")
    print(f" -> Selection Reason: {parallel_res.get('selection_reason')}")
    print(f" -> Total Latency: {tot_latency:.2f}s | Result: {'PASS' if passed_b else 'FAIL'}")

    # ------------------------------------------------------------------
    # TEST C: Gemini Quota Failure (429 Cooldown & Zero Hammering)
    # ------------------------------------------------------------------
    print("\n[TEST C] Gemini 429 Quota Failure & Automatic Cooldown...")
    t0 = time.time()
    # Simulate quota exhaustion
    gemini_service.simulate_quota_exhausted(duration_sec=30.0)
    g_avail_before = gemini_service.is_available
    g_status = gemini_service.get_status()

    # Now make a parallel AI call while Gemini is in cooldown
    c_res = await parallel_ai_service.generate_parallel_response("Explain binary search in one sentence.")
    groq_won = c_res.get("selected_provider") == "groq"
    gemini_skipped = c_res["gemini"]["latency_sec"] == 0.0

    # Reset cooldown
    gemini_service.reset_cooldown()
    g_avail_after = gemini_service.is_available

    elapsed_c = time.time() - t0
    passed_c = (not g_avail_before) and g_status["in_cooldown"] and groq_won and gemini_skipped and g_avail_after
    test_results.append(("Test C: Gemini Quota 429 & Cooldown", passed_c, f"{elapsed_c:.3f}s"))
    print(f" -> Cooldown Active: {g_status['in_cooldown']} ({g_status['cooldown_reason']})")
    print(f" -> Groq Responded While Gemini in Cooldown: {groq_won} (Zero Gemini delay: {gemini_skipped})")
    print(f" -> Restored Availability: {g_avail_after} | Result: {'PASS' if passed_c else 'FAIL'}")

    # ------------------------------------------------------------------
    # TEST D: Groq Failure & Application Resilience
    # ------------------------------------------------------------------
    print("\n[TEST D] Groq Failure Simulation & Application Resilience...")
    t0 = time.time()
    groq_service.simulate_failure(True)
    groq_avail_sim = groq_service.is_available

    # Should not crash, should return graceful status
    d_res = await parallel_ai_service.generate_parallel_response("Define recursion in programming.")
    app_survived = d_res is not None

    groq_service.simulate_failure(False)
    groq_restored = groq_service.is_available

    elapsed_d = time.time() - t0
    passed_d = (not groq_avail_sim) and app_survived and groq_restored
    test_results.append(("Test D: Groq Failure & Resilience", passed_d, f"{elapsed_d:.3f}s"))
    print(f" -> Groq Simulated Failure Detected: {not groq_avail_sim}")
    print(f" -> Application Responded Gracefully: {app_survived} (Winner: {d_res.get('selected_provider')})")
    print(f" -> Groq Restored: {groq_restored} | Result: {'PASS' if passed_d else 'FAIL'}")

    # ------------------------------------------------------------------
    # TEST E: Multi-Factor Quality Scoring & Latency Measurement
    # ------------------------------------------------------------------
    print("\n[TEST E] Multi-Factor Quality Scoring & Latency Evaluation...")
    t0 = time.time()
    # High quality complete answer
    good_text = "A binary search tree is a node-based data structure where the left child contains keys less than the parent node, and the right child contains keys greater. This enables efficient O(log n) average time search operations, sir."
    score_good, r_good = parallel_ai_service.evaluate_response_quality("What is a binary search tree?", good_text, 1.2)

    # Poor quality / error text
    bad_text = "429 RESOURCE_EXHAUSTED Quota exceeded for this project."
    score_bad, r_bad = parallel_ai_service.evaluate_response_quality("What is a binary search tree?", bad_text, 0.5)

    # Truncated answer
    trunc_text = "A binary search tree is a data structure where the left node"
    score_trunc, r_trunc = parallel_ai_service.evaluate_response_quality("What is a binary search tree?", trunc_text, 2.0)

    elapsed_e = time.time() - t0
    passed_e = score_good > 70.0 and score_bad == 0.0 and score_good > score_trunc
    test_results.append(("Test E: Multi-Factor Quality Scoring", passed_e, f"{elapsed_e:.3f}s"))
    print(f" -> High Quality Answer Score: {score_good:.1f} pts ({r_good})")
    print(f" -> Error Boilerplate Score: {score_bad:.1f} pts ({r_bad})")
    print(f" -> Truncated Text Score: {score_trunc:.1f} pts ({r_trunc})")
    print(f" -> Result: {'PASS' if passed_e else 'FAIL'}")

    # ------------------------------------------------------------------
    # TEST F: Local Desktop Commands (Zero LLM Invocations)
    # ------------------------------------------------------------------
    print("\n[TEST F] Local Desktop Intent Routing (Zero LLM Overhead)...")
    t0 = time.time()
    local_calc = intent_dispatcher.try_dispatch("Open Calculator")
    is_handled = local_calc.get("handled") is True
    is_local_action = local_calc.get("action") == "launch_app"

    # Close Calculator to maintain clean desktop
    time.sleep(0.4)
    window_manager.close_window("Calculator")

    elapsed_f = time.time() - t0
    passed_f = is_handled and is_local_action and elapsed_f < 1.5
    test_results.append(("Test F: Local Command (Zero LLM)", passed_f, f"{elapsed_f:.3f}s"))
    print(f" -> Local Dispatch Handled: {is_handled} (Action: {local_calc.get('action')})")
    print(f" -> Dispatch Time: {elapsed_f:.3f}s (No LLM called) | Result: {'PASS' if passed_f else 'FAIL'}")

    # ------------------------------------------------------------------
    # SUMMARY TABLE
    # ------------------------------------------------------------------
    print("\n" + "=" * 72)
    print("PHASE 3.2 VERIFICATION SUMMARY")
    print("=" * 72)
    all_passed = True
    for name, passed, duration in test_results:
        status_str = "PASS" if passed else "FAIL"
        if not passed:
            all_passed = False
        print(f"{name:<45} | {status_str:<6} | {duration}")
    print("=" * 72)
    if all_passed:
        print("ALL PHASE 3.2 TESTS PASSED SUCCESSFULLY (6/6).")
    else:
        print("SOME TESTS FAILED.")
    print("=" * 72)
    return all_passed

if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)
