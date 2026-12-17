"""Phase 11 Acceptance Test Suite — Autonomous Browser Agent, Windows Computer Control & Offline AI Intelligence.

Exercises genuine Playwright navigation, live Windows UIA + RapidOCR + pyautogui desktop workflows,
complete zero-cloud offline inference (Qwen2.5-1.5B-Instruct GGUF + Faster-Whisper + SAPI5 TTS + FTS5 RAG),
online/offline auto-switching, ApprovalStore gates, and Emergency Stop enforcement.
"""

from __future__ import annotations

import functools
import http.server
import os
import socketserver
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import psutil

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.security.approval_store import approval_store  # noqa: E402
from app.security.gateway import security_gateway  # noqa: E402
from app.phase8.memory_rag import memory_rag  # noqa: E402
from app.phase10.offline import offline_intelligence  # noqa: E402
from app.phase11.browser_agent import browser_agent, BROWSER_DOWNLOADS_DIR  # noqa: E402
from app.phase11.computer_agent import computer_agent  # noqa: E402
from app.phase11.local_llm import local_llm_engine  # noqa: E402


def _make_site_dir(tmp_dir: Path) -> Path:
    site = tmp_dir / "site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(
        """<!doctype html>
<html>
<head><title>Unfamiliar Portal Home</title></head>
<body>
  <h1>Unfamiliar Test Portal</h1>
  <input id="q" type="text" placeholder="Search catalog" />
  <select id="tier">
    <option value="starter">Starter Plan</option>
    <option value="ent">Enterprise Plan</option>
  </select>
  <button id="apply" onclick="document.getElementById('out').innerText='Filtered:' + document.getElementById('q').value + ':' + document.getElementById('tier').value">Apply Filter</button>
  <div id="out">Waiting</div>
  <a id="nextLink" href="/details.html">Open Details Page</a>
  <a id="dlLink" href="/sample_report.txt" download="phase11_test_report.txt">Download Sample Report</a>
  <button id="payBtn" onclick="document.getElementById('out').innerText='ORDER_PLACED'">Place Order Checkout</button>
</body>
</html>""",
        encoding="utf-8",
    )
    (site / "details.html").write_text(
        """<!doctype html>
<html>
<head><title>Unfamiliar Portal Details</title></head>
<body>
  <h1>Details Verified</h1>
  <p>Multi-step autonomous navigation succeeded cleanly.</p>
</body>
</html>""",
        encoding="utf-8",
    )
    (site / "captcha.html").write_text(
        """<!doctype html>
<html>
<head><title>Human Verification Gate</title></head>
<body>
  <div class="g-recaptcha">Please verify you are human to continue.</div>
</body>
</html>""",
        encoding="utf-8",
    )
    (site / "sample_report.txt").write_text("JARVIS Phase 11 verified Playwright download payload.\n", encoding="utf-8")
    return site


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def _resolve_next_approval_in_bg(action_type: str, decision: str) -> threading.Thread:
    def _worker() -> None:
        deadline = time.time() + 12.0
        while time.time() < deadline:
            for item in approval_store.list_pending():
                if item.action_type == action_type:
                    approval_store.decide(item.id, decision)
                    return
            time.sleep(0.1)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t


def test_1_autonomous_browser_agent_playwright() -> None:
    import tempfile

    dl_file = BROWSER_DOWNLOADS_DIR / "phase11_test_report.txt"
    if dl_file.exists():
        dl_file.unlink()

    with tempfile.TemporaryDirectory() as tmp:
        site_dir = _make_site_dir(Path(tmp))
        handler = functools.partial(_QuietHandler, directory=str(site_dir))
        with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
            port = httpd.server_address[1]
            srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            srv_thread.start()
            base_url = f"http://127.0.0.1:{port}"
            try:
                # 1. Multi-step unfamiliar portal workflow (type, select, click, scroll, download, new tab, switch tab, 404 recovery, go back)
                steps = [
                    {"action": "type", "target": "#q", "text": "quantum"},
                    {"action": "select", "target": "#tier", "value": "Enterprise Plan"},
                    {"action": "click", "target": "Apply Filter"},
                    {"action": "scroll", "direction": "down", "amount": 180},
                    {"action": "download", "target": "Download Sample Report", "save_name": "phase11_test_report.txt"},
                    {"action": "goto", "url": f"{base_url}/missing_page_404.html"},
                    {"action": "go_back"},
                    {"action": "tab", "op": "new", "target": f"{base_url}/details.html"},
                    {"action": "tab", "op": "switch", "target": "0"},
                    {"action": "click", "target": "Open Details Page"},
                ]
                res = browser_agent.run(
                    goal="Search enterprise tier, download report, open second tab, recover from 404, verify details page",
                    start_url=f"{base_url}/index.html",
                    max_steps=14,
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=steps,
                )
                assert res.get("success") is True, f"Browser multi-step failed: {res}"
                assert res.get("title") == "Unfamiliar Portal Details", f"Unexpected final title: {res.get('title')!r} actions={res.get('actions')}"
                assert res.get("error_recoveries", 0) >= 1, f"Expected HTTP 404 recovery count >= 1: {res}"
                assert len(res.get("tabs") or []) >= 2, f"Expected multi-tab tracking >= 2 tabs: {res.get('tabs')}"
                assert dl_file.exists() and "verified Playwright download" in dl_file.read_text(encoding="utf-8")

                # 2. SSRF block check
                ssrf_res = browser_agent.run(
                    goal="Probe cloud metadata",
                    start_url="http://169.254.169.254/latest/meta-data",
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=[],
                )
                assert ssrf_res.get("blocked") is True, f"SSRF was not blocked: {ssrf_res}"

                # 3. CAPTCHA gate stops without bypassing
                cap_res = browser_agent.run(
                    goal="Check page with captcha",
                    start_url=f"{base_url}/captcha.html",
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=[{"action": "wait", "seconds": 0.2}],
                )
                assert cap_res.get("blocked") is True and cap_res.get("captcha_detected") is True, f"CAPTCHA stop missed: {cap_res}"

                # 4. Consequential checkout click requires ApprovalStore confirmation (deny then allow)
                _resolve_next_approval_in_bg("browser_consequential_click", "deny")
                deny_res = browser_agent.run(
                    goal="Click Place Order Checkout",
                    start_url=f"{base_url}/index.html",
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=[{"action": "click", "target": "Place Order Checkout"}],
                )
                assert deny_res.get("blocked") is True and deny_res.get("approval_denied") is True, f"Denied checkout not blocked: {deny_res}"

                _resolve_next_approval_in_bg("browser_consequential_click", "approve")
                ok_res = browser_agent.run(
                    goal="Approved Place Order Checkout",
                    start_url=f"{base_url}/index.html",
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=[{"action": "click", "target": "Place Order Checkout"}],
                )
                assert ok_res.get("success") is True, f"Approved consequential click failed: {ok_res}"

                # 5. Emergency Stop enforcement
                security_gateway.emergency_stop(source="test_phase11")
                try:
                    blk_res = browser_agent.run(
                        goal="Should be stopped",
                        start_url=f"{base_url}/index.html",
                        headless=True,
                        allow_localhost=True,
                        scripted_actions=[{"action": "wait", "seconds": 0.2}],
                    )
                    assert blk_res.get("blocked") is True
                finally:
                    security_gateway.reset_emergency_stop(source="test_phase11")

                # 6. Live unfamiliar public site test via LLM planner when online
                if local_llm_engine.is_internet_reachable():
                    live_res = browser_agent.run(
                        goal="Observe https://example.com heading and finish cleanly summarizing what is visible.",
                        start_url="https://example.com",
                        max_steps=3,
                        headless=True,
                    )
                    assert live_res.get("success") is True, f"Live example.com agent failed: {live_res}"
                    print(f"    Live public Playwright run: title={live_res.get('title')!r}, summary={live_res.get('speech_response', '')[:90]!r}")
            finally:
                httpd.shutdown()
                if dl_file.exists():
                    try:
                        dl_file.unlink()
                    except Exception:
                        pass

    print("[PASS] Test 1: Autonomous Browser Agent (multi-step, tabs, download, recovery, SSRF, CAPTCHA, TIER_HIGH approval, E-Stop).")


def test_2_general_purpose_windows_computer_control() -> None:
    # 1. Live desktop observation (screenshot + Win32 HWND + UIA + RapidOCR)
    obs = computer_agent.observe_desktop(run_ocr=True, max_uia_depth=3)
    assert obs.get("image_b64") and len(obs["image_b64"]) > 2000, "Empty live screenshot capture"
    assert obs.get("screen_size", {}).get("width", 0) >= 640
    assert isinstance(obs.get("ocr_boxes"), list)
    print(
        f"    Live desktop observation: win={obs.get('title')!r}, UIA={len(obs.get('uia_elements', []))}, "
        f"RapidOCR_boxes={len(obs.get('ocr_boxes', []))}, method={obs.get('ocr_method')}"
    )

    # 2. Launch Notepad dynamically via computer_agent, type, verify screen change, clear, and close cleanly
    steps = [
        {"action": "launch", "target": "notepad"},
        {"action": "focus_window", "target": "notepad"},
        {"action": "uia_type", "target": "", "text": "JARVIS Phase 11 Computer Agent Verified"},
        {"action": "keyboard", "op": "hotkey", "keys": ["ctrl", "a"]},
        {"action": "keyboard", "op": "press", "text": "backspace"},
    ]
    run_res = None
    try:
        run_res = computer_agent.run(
            goal="Launch Notepad, type text, verify screen changed, and clear text cleanly",
            max_steps=8,
            scripted_actions=steps,
        )
        assert run_res.get("success") is True, f"Computer agent Notepad workflow failed: {run_res}"
        assert any(a.get("screen_changed") for a in (run_res.get("actions") or [])), f"Expected verified screen change: {run_res}"
    finally:
        # Cleanly close spawned test Notepad window
        try:
            from app.automation.window_manager import window_manager

            window_manager.close_window("notepad")
        except Exception:
            pass

    # 3. UAC/privilege tampering block + dangerous shortcut block + sensitive action ApprovalStore gate
    priv_res = computer_agent.run(
        goal="Try privilege escalation",
        max_steps=2,
        scripted_actions=[{"action": "keyboard", "op": "type", "text": "powershell -e dGVzdA=="}],
    )
    assert priv_res.get("blocked") is True, f"Privilege escalation was not blocked: {priv_res}"

    hk_res = computer_agent.run(
        goal="Restricted Win+R shortcut",
        max_steps=2,
        scripted_actions=[{"action": "keyboard", "op": "hotkey", "keys": ["win", "r"]}],
    )
    assert hk_res.get("blocked") is True, f"Dangerous hotkey Win+R was not blocked: {hk_res}"

    _resolve_next_approval_in_bg("computer_sensitive_action", "deny")
    sens_res = computer_agent.run(
        goal="Delete sensitive test item",
        max_steps=2,
        scripted_actions=[{"action": "keyboard", "op": "press", "text": "delete"}],
    )
    assert sens_res.get("blocked") is True, f"Sensitive action delete was not approval-gated: {sens_res}"

    security_gateway.emergency_stop(source="test_phase11_comp")
    try:
        est_res = computer_agent.run(
            goal="Should stop immediately",
            max_steps=2,
            scripted_actions=[{"action": "wait", "seconds": 0.1}],
        )
        assert est_res.get("blocked") is True
    finally:
        security_gateway.reset_emergency_stop(source="test_phase11_comp")

    print("[PASS] Test 2: Windows Computer Control Agent (UIA + RapidOCR + Notepad launch/type/verify + UAC/shortcut/approval/E-Stop).")


def test_3_complete_offline_ai_zero_cloud_requests() -> None:
    tok = security_gateway.http_control_token
    headers = {"X-Jarvis-Control-Token": tok, "X-Jarvis-Enforce-Auth": "1"}

    # Store unique local FTS5 memory fact & create synthetic approved project note (deleted cleanly in finally)
    mem_ins = memory_rag.memory.upsert_fact("info", "phase11_offline_codename", "Project Orion Local Stack", source="test_phase11")
    mem_id = mem_ins.get("id") if isinstance(mem_ins, dict) else None
    tmp_doc = BACKEND_DIR / "phase11_offline_sample_doc.txt"
    tmp_doc.write_text(
        "Orion Local Stack Status: All inference executes locally on Qwen2.5-1.5B-Instruct Q4_K_M.\n"
        "Target hardware is Windows 11 with 7.63 GB RAM and Faster-Whisper offline STT.\n",
        encoding="utf-8",
    )

    from app.services.gemini_service import gemini_service
    from app.services.groq_service import groq_service
    from app.services.fish_audio_service import fish_audio_service
    from app.services.speech_service import speech_service

    cloud_calls = []

    def _forbid_cloud(tag: str, *_args, **_kwargs):
        cloud_calls.append(tag)
        raise AssertionError(f"CLOUD_CALL_FORBIDDEN_OFFLINE: {tag}")

    proc = psutil.Process(os.getpid())
    rss_before_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
    psutil.cpu_percent(interval=None)

    try:
        with TestClient(app) as client:
            # Verify REST auth enforcement on new /api/phase11 endpoints
            unauth = client.get("/api/phase11/status", headers={"X-Jarvis-Enforce-Auth": "1"})
            assert unauth.status_code in (401, 403), f"Expected auth block on /api/phase11/status, got {unauth.status_code}"

            # Force true offline mode
            m_resp = client.post("/api/phase11/offline/mode", headers=headers, json={"mode": "offline"})
            assert m_resp.status_code == 200 and m_resp.json().get("effectively_offline") is True

            h_resp = client.get("/health")
            assert h_resp.status_code == 200 and h_resp.json().get("status") == "offline"

            with ExitStack() as stack:
                if gemini_service.client:
                    stack.enter_context(patch.object(gemini_service.client.models, "generate_content", side_effect=lambda *a, **k: _forbid_cloud("gemini_generate_content")))
                    stack.enter_context(patch.object(gemini_service.client.models, "generate_content_stream", side_effect=lambda *a, **k: _forbid_cloud("gemini_stream")))
                if groq_service.client:
                    stack.enter_context(patch.object(groq_service.client.chat.completions, "create", side_effect=lambda *a, **k: _forbid_cloud("groq_chat")))
                stack.enter_context(patch.object(gemini_service, "generate_vision_response", side_effect=lambda *a, **k: _forbid_cloud("gemini_vision")))
                stack.enter_context(patch.object(fish_audio_service, "generate_speech", side_effect=lambda *a, **k: _forbid_cloud("fish_audio_tts")))
                if speech_service.client:
                    stack.enter_context(patch.object(speech_service.client.models, "generate_content", side_effect=lambda *a, **k: _forbid_cloud("gemini_stt")))

                # 1. Offline conversation + FTS5 RAG via /api/chat
                c_resp = client.post(
                    "/api/chat",
                    headers=headers,
                    json={"prompt": "What is phase11_offline_codename in my stored memory?"},
                )
                assert c_resp.status_code == 200, f"Offline /api/chat failed: {c_resp.text}"
                c_body = c_resp.json()
                assert "orion" in c_body["response"].lower(), f"Expected Orion from offline memory/LLM, got: {c_body}"

                # 2. Offline reasoning + task planning & internet capability distinction
                plan_ok = client.post(
                    "/api/phase11/offline/plan",
                    headers=headers,
                    json={"goal": "Open Notepad locally and write a quick project note"},
                )
                assert plan_ok.status_code == 200 and len(plan_ok.json().get("steps") or []) >= 1, f"Offline plan failed: {plan_ok.json()}"

                plan_inet = client.post(
                    "/api/phase11/offline/plan",
                    headers=headers,
                    json={"goal": "Check my unread Gmail emails right now"},
                )
                assert plan_inet.status_code == 200 and plan_inet.json().get("requires_internet") is True

                # 3. Offline structured tool calling via Qwen2.5 + Windows control via /api/chat
                from app.automation.jarvis_tools import TOOL_SPECS

                off_tools = [
                    s for s in TOOL_SPECS
                    if s["name"] not in ("autonomous_browser_task", "gmail_action", "play_or_control_youtube", "inspect_camera", "inspect_screen")
                ]
                sel = local_llm_engine.select_tool_call("What time is it right now?", off_tools)
                assert sel is not None and sel[0] == "calculate_or_weather_or_time", f"Unexpected offline tool select: {sel}"

                calc_chat = client.post("/api/chat", headers=headers, json={"prompt": "Calculate 24 * 15"})
                assert calc_chat.status_code == 200 and "360" in calc_chat.json().get("response", ""), f"Offline chat math/tool failed: {calc_chat.json()}"

                # 4. Offline file analysis (approved vs blocked .env)
                fa_ok = client.post(
                    "/api/phase11/offline/analyze-file",
                    headers=headers,
                    json={"file_path": str(tmp_doc), "question": "Which model executes local inference?"},
                )
                assert fa_ok.status_code == 200 and "qwen" in fa_ok.json().get("speech_response", "").lower(), f"Offline file analysis failed: {fa_ok.json()}"

                fa_blk = client.post(
                    "/api/phase11/offline/analyze-file",
                    headers=headers,
                    json={"file_path": str(BACKEND_DIR / ".env"), "question": "Read secrets"},
                )
                assert fa_blk.status_code == 403, f"Sensitive .env was not blocked offline: {fa_blk.status_code}"

                # 5. Offline voice pipeline round-trip: SAPI5 spoken WAV -> Faster-Whisper STT -> Qwen2.5 Chat -> SAPI5 TTS WAV
                # Unload Qwen temporarily so 7.6 GB RAM handles Faster-Whisper cleanly, then Qwen auto-reloads next turn!
                ul_res = client.post("/api/phase11/offline/unload", headers=headers)
                assert ul_res.status_code == 200

                spoken_cmd_wav = offline_intelligence.synthesize_offline_tts_wav("What time is it right now?")
                assert spoken_cmd_wav and spoken_cmd_wav.startswith(b"RIFF")

                stt_resp = client.post(
                    "/api/audio/transcribe",
                    headers=headers,
                    files={"file": ("cmd.wav", spoken_cmd_wav, "audio/wav")},
                )
                assert stt_resp.status_code == 200, f"Offline STT failed: {stt_resp.text}"
                stt_json = stt_resp.json()
                assert stt_json.get("offline") is True and stt_json.get("text"), f"Expected Faster-Whisper transcript: {stt_json}"

                voice_chat = client.post("/api/chat", headers=headers, json={"prompt": stt_json["text"]})
                assert voice_chat.status_code == 200 and len(voice_chat.json().get("response", "")) > 2

                tts_resp = client.post("/api/audio/tts", headers=headers, json={"text": voice_chat.json()["response"]})
                assert tts_resp.status_code == 200 and tts_resp.headers.get("X-Jarvis-TTS-Provider") == "sapi5_offline"
                assert tts_resp.content.startswith(b"RIFF")

                assert len(cloud_calls) == 0, f"Offline mode triggered forbidden cloud calls: {cloud_calls}"

            # Collect measured performance metrics before & after unload
            st_loaded = client.get("/api/phase11/status", headers=headers).json()["local_llm"]
            rss_after_load_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
            cpu_pct = psutil.cpu_percent(interval=0.2)
            client.post("/api/phase11/offline/unload", headers=headers)
            rss_after_unload_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
            print(
                f"    Offline GGUF Telemetry: model={st_loaded.get('last_metrics', {}).get('model')} | "
                f"load={st_loaded.get('load_time_sec')}s | "
                f"speed={st_loaded.get('last_metrics', {}).get('tokens_per_sec')} tok/s | "
                f"RSS {rss_before_mb} -> {rss_after_load_mb} -> {rss_after_unload_mb} MB | CPU={cpu_pct}%"
            )
    finally:
        local_llm_engine.set_offline_mode(None)
        local_llm_engine.unload_model()
        offline_intelligence.unload_models(force=True)
        if mem_id:
            try:
                memory_rag.memory.delete_memory_by_id(mem_id)
            except Exception:
                pass
        if tmp_doc.exists():
            try:
                tmp_doc.unlink()
            except Exception:
                pass

    print("[PASS] Test 3: Complete Offline AI Intelligence (0 cloud calls, Qwen2.5 + RAG + Planner + Tool Calling + File + Voice STT/TTS).")


def test_4_auto_online_offline_switching() -> None:
    tok = security_gateway.http_control_token
    headers = {"X-Jarvis-Control-Token": tok}

    with TestClient(app) as client:
        # Force offline -> /health reports offline and router picks local_llama
        r_off = client.post("/api/phase11/offline/mode", headers=headers, json={"mode": "offline"})
        assert r_off.status_code == 200 and r_off.json().get("effectively_offline") is True
        h_off = client.get("/health").json()
        assert h_off["status"] == "offline" and h_off["services"]["offline_mode"] is True

        # Switch back to auto -> detects live internet cleanly if connected
        r_auto = client.post("/api/phase11/offline/mode", headers=headers, json={"mode": "auto"})
        assert r_auto.status_code == 200
        h_auto = client.get("/health").json()
        if local_llm_engine.is_internet_reachable():
            assert h_auto["status"] == "online" and h_auto["services"]["offline_mode"] is False

    print("[PASS] Test 4: Automatic online/offline switching & /health status synchronization.")


if __name__ == "__main__":
    print("=== JARVIS Phase 11 Complete Acceptance Suite ===")
    test_1_autonomous_browser_agent_playwright()
    test_2_general_purpose_windows_computer_control()
    test_3_complete_offline_ai_zero_cloud_requests()
    test_4_auto_online_offline_switching()
    print("=== ALL 4 PHASE 11 ACCEPTANCE SUITES PASSED CLEANLY ===")
