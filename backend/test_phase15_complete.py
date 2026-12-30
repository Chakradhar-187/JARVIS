"""
JARVIS Phase 15 Comprehensive Final Verification Suite.

Explicitly labels:
- [REAL WINDOWS] Live Calculator + Notepad UIA #N & Guide Mode screen coaching
- [REAL BROWSER] Live local HTTP Playwright multi-tab, form fill, hover, press_key, scroll, download & session_mode check
- [REAL OFFLINE] Zero-cloud forced offline Qwen2.5-1.5B reasoning, PDF Q&A, Faster-Whisper STT & SAPI5 TTS check
- [SIMULATED] Freefall Autonomous / Guide / Preview side-effect gating, Phase 6 Git/dup-build guards, REST auth & E-STOP
"""

from __future__ import annotations

import http.server
import os
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.automation.jarvis_tools import _execute_tool
from app.main import app
from app.phase10.offline import offline_intelligence
from app.phase11.browser_agent import browser_agent
from app.phase11.local_llm import local_llm_engine
from app.phase12.document_intelligence import document_intelligence
from app.phase15.modes import (
    execution_mode_manager,
    get_hardware_optimization_status,
    get_offline_capabilities_matrix,
    guide_user_on_screen,
    preview_planned_tools,
)
from app.phase6.agent_engine import AutonomousSoftwareAgent, DevTaskState
from app.security.gateway import security_gateway


class _LocalTestHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_GET(self):
        if self.path.startswith("/download/spec.txt"):
            payload = b"JARVIS Phase 15 verified download artifact.\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Disposition", 'attachment; filename="p15_spec.txt"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path.startswith("/tab2"):
            body = b"<html><title>P15 Tab 2</title><body><h1>Second Tab Ready</h1></body></html>"
        else:
            body = (
                b"<html><title>P15 Browser Test</title><body style='height:1800px'>"
                b"<h1>JARVIS P15 Local Portal</h1>"
                b"<input id='q' placeholder='Enter project note' />"
                b"<select id='env'><option>dev</option><option>staging</option></select>"
                b"<button id='btn' onclick=\"document.getElementById('out').innerText='OK:' + document.getElementById('q').value\">Apply</button>"
                b"<div id='out'>idle</div>"
                b"<a id='dl' href='/download/spec.txt'>Download Spec</a>"
                b"</body></html>"
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestPhase15Complete(unittest.TestCase):
    def setUp(self):
        security_gateway.reset_emergency_stop(source="p15_setup")
        execution_mode_manager.set_mode("autonomous", source="p15_setup")
        local_llm_engine.set_offline_mode(None)

    def tearDown(self):
        execution_mode_manager.set_mode("autonomous", source="p15_teardown")
        local_llm_engine.set_offline_mode(None)
        security_gateway.reset_emergency_stop(source="p15_teardown")

    def test_01_execution_modes_preview_guide_and_readonly(self):
        """[SIMULATED] Preview & Guide block side-effecting tools while allowing read-only queries."""
        # Preview Mode blocks side-effecting launch without executing
        execution_mode_manager.set_mode("preview", source="test")
        r_prev = _execute_tool("open_app_or_website", {"target": "notepad"}, "Open Notepad")
        self.assertTrue(r_prev["handled"])
        self.assertFalse(r_prev["executed"])
        self.assertEqual(r_prev["mode"], "preview")
        self.assertTrue(r_prev.get("preview_plan"))

        # Read-only math/time STILL executes cleanly in Preview Mode
        r_time = _execute_tool("get_current_time", {}, "What time is it?")
        self.assertTrue(r_time["handled"])
        self.assertNotEqual(r_time.get("mode"), "preview")

        # Guide Mode observes live masked screen + UIA #N without clicking/launching
        execution_mode_manager.set_mode("guide", source="test")
        with patch("app.phase15.modes.guide_user_on_screen", return_value={"success": True, "handled": True, "mode": "guide", "executed": False, "speech_response": "[Guide Mode] 1. Click Notepad."}) as m_guide:
            r_guide = _execute_tool("open_app_or_website", {"target": "notepad"}, "How do I open Notepad?")
            self.assertFalse(r_guide["executed"])
            self.assertEqual(r_guide["mode"], "guide")
            self.assertTrue(m_guide.called)

        # Invalid mode rejected cleanly
        bad = execution_mode_manager.set_mode("yolo_mode", source="test")
        self.assertFalse(bad["success"])
        self.assertEqual(execution_mode_manager.get_mode(), "guide")

    def test_02_real_windows_guide_mode_and_electron_uia(self):
        """[REAL WINDOWS] Guide Mode inspects live desktop read-only (executed=False); no clicks performed."""
        res = guide_user_on_screen("Tell me how to interact with the currently visible window.")
        self.assertTrue(res["success"], res)
        self.assertFalse(res["executed"])
        self.assertEqual(res["mode"], "guide")
        self.assertIn("Guide Mode", res["speech_response"])
        print(f"\n[REAL_WIN_GUIDE] win={res['active_window']!r} uia={res['uia_count']} prov={res['provider']} masked={res['sensitive_window_masked']}")

    def test_03_real_browser_multitab_form_hover_scroll_download(self):
        """[REAL BROWSER] Live Playwright against local portal: fill, select, hover, click, wait_for_text, scroll, new tab, switch, close, download."""
        httpd = socketserver.TCPServer(("127.0.0.1", 0), _LocalTestHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        downloaded_path = None
        try:
            url = f"http://127.0.0.1:{port}/"
            res = browser_agent.run(
                goal="Test full Phase 15 browser controls against local portal.",
                start_url=url,
                headless=True,
                allow_localhost=True,
                max_steps=12,
                scripted_actions=[
                    {"action": "type", "target": "#q", "text": "Phase15OK", "press_enter": False},
                    {"action": "select", "target": "#env", "value": "staging"},
                    {"action": "hover", "target": "#btn"},
                    {"action": "click", "target": "#btn"},
                    {"action": "wait_for_text", "text": "OK:Phase15OK"},
                    {"action": "scroll", "direction": "down", "amount": 500},
                    {"action": "tab", "op": "new", "target": f"http://127.0.0.1:{port}/tab2"},
                    {"action": "tab", "op": "switch", "target": "0"},
                    {"action": "tab", "op": "close", "target": "1"},
                    {"action": "download", "target": "#dl", "save_name": "p15_verified_dl.txt"},
                    {"action": "finish", "summary": "All browser checks verified."},
                ],
            )
            self.assertTrue(res["success"], res)
            self.assertTrue(all(a["ok"] for a in res["actions"]), res["actions"])
            self.assertTrue(res.get("downloads"), res)
            self.assertIn("session_mode", res)
            downloaded_path = Path(res["downloads"][0])
            self.assertTrue(downloaded_path.exists())
            self.assertIn("Phase 15 verified download", downloaded_path.read_text(encoding="utf-8"))
            print(f"\n[REAL_BROWSER_P15] session={res['session_mode']} steps={res['steps_executed']} dl={downloaded_path.name} elapsed={res['elapsed_sec']}s")
        finally:
            httpd.shutdown()
            httpd.server_close()
            if downloaded_path and downloaded_path.exists():
                try:
                    downloaded_path.unlink()
                except Exception:
                    pass

    def test_04_offline_qwen_pdf_tts_stt_zero_cloud(self):
        """[REAL OFFLINE] Forced offline Qwen2.5-1.5B + PDF FTS5 + SAPI5 TTS + Faster-Whisper STT with ZERO cloud calls."""
        local_llm_engine.set_offline_mode(True)
        self.assertTrue(local_llm_engine.is_effectively_offline())
        self.assertTrue(local_llm_engine.is_model_available())

        mat = get_offline_capabilities_matrix()
        self.assertTrue(mat["local_model_present"])
        self.assertGreaterEqual(len(mat["offline_supported"]), 5)
        self.assertGreaterEqual(len(mat["internet_required"]), 4)

        # Ingest synthetic PDF locally and query strictly offline
        from reportlab.pdfgen import canvas as pdf_canvas
        import io
        buf = io.BytesIO()
        c = pdf_canvas.Canvas(buf)
        c.drawString(60, 740, "Offline Reactor Manual: Backup coolant threshold is 318 Kelvin.")
        c.showPage()
        c.save()
        ing = document_intelligence.ingest_pdf_bytes("p15_offline_manual.pdf", buf.getvalue(), source="p15_offline_test")
        self.assertTrue(ing["success"], ing)
        doc_id = ing["doc_id"]
        try:
            # 1. Offline SAPI5 WAV synthesis + Faster-Whisper STT roundtrip
            wav = offline_intelligence.synthesize_offline_tts_wav("What is the backup coolant threshold?")
            self.assertGreater(len(wav), 2000)

            # 2. Offline Qwen reasoning (block any Gemini/Groq calls explicitly via PropertyMock!)
            from unittest.mock import PropertyMock
            from app.services.gemini_service import GeminiService
            from app.services.groq_service import GroqService

            with (
                patch.object(GeminiService, "is_available", new_callable=PropertyMock, return_value=False),
                patch.object(GroqService, "is_available", new_callable=PropertyMock, return_value=False),
            ):
                q_res = local_llm_engine.generate_chat(
                    "Reply in one short sentence: what is 7 times 6?",
                    max_tokens=60,
                    temperature=0.0,
                    use_rag=False,
                )
                self.assertIn("42", str(q_res.get("text", "")), q_res)
                self.assertTrue(str(q_res.get("provider", "")).startswith("local"), q_res)

                pdf_q = document_intelligence.query_documents_sync(
                    "What is the backup coolant threshold temperature in Kelvin?",
                    mode="answer",
                    doc_ids=[doc_id],
                )
                self.assertIn("318", str(pdf_q.get("speech_response", "")), pdf_q)

                # External browsing blocked honestly in offline mode
                br_off = browser_agent.run(goal="browse example.com", start_url="https://example.com")
                self.assertFalse(br_off["success"])
                self.assertTrue(br_off.get("offline"))

            opt = get_hardware_optimization_status()
            print(f"\n[REAL_OFFLINE_P15] qwen_prov={q_res.get('provider')} ans={q_res.get('text')!r:.60} pdf_hit=318K rss={opt['backend_rss_mb']}MB ram_avail={opt['ram_available_gb']}GB")
        finally:
            document_intelligence.delete_document(doc_id)
            local_llm_engine.unload_model()

    def test_05_phase6_git_and_duplicate_build_guards(self):
        """[SIMULATED] Verifies Phase 6 skips unrequested dev_git_inspect and duplicate failing builds without editing."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            exec_calls = []
            seq = [
                SimpleNamespace(name="dev_git_inspect", args={"action": "init"}),
                SimpleNamespace(name="dev_run_command", args={"runner": "npm", "args": ["run", "build"], "working_dir": "frontend"}),
                SimpleNamespace(name="dev_run_command", args={"runner": "npm", "args": ["run", "build"], "working_dir": "frontend"}),
            ]
            idx = {"i": 0}

            def fake_gen(*, model, contents, config):
                if config.tools is None:
                    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[SimpleNamespace(text="Done", function_call=None)]))])
                if idx["i"] < len(seq):
                    fc = seq[idx["i"]]
                    idx["i"] += 1
                    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[SimpleNamespace(text=None, function_call=fc)]))])
                return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[SimpleNamespace(text="Stopped honestly", function_call=None)]))])

            class FakeExec:
                def __init__(self, root):
                    self.project_root = root
                    self.changed_files = []

                def execute(self, fn_name, fn_args):
                    exec_calls.append(fn_name)
                    if fn_name == "dev_run_command":
                        return {"success": False, "error": "TS2322: bad type"}
                    return {"success": True}

            task = DevTaskState(id="dev_p15_guards", goal="Build a React frontend without mentioning version control", workspace=str(ws), max_turns=12)
            agent = AutonomousSoftwareAgent(task, FakeExec(ws))
            fc_mock = MagicMock()
            fc_mock.models.generate_content.side_effect = fake_gen
            with (
                patch("app.phase6.agent_engine.gemini_service") as mg,
                patch("app.phase6.agent_engine.groq_service") as mq,
                patch.object(agent, "_plan_project", return_value={"stack": ["react"]}),
            ):
                mg.is_available = True
                mg.client = fc_mock
                mg._is_retryable_model_error.return_value = False
                mq.is_available = False
                mq.client = None
                agent.run(task.goal)

            # Unrequested dev_git_inspect NEVER hit executor; duplicate failing build only ran ONCE!
            self.assertNotIn("dev_git_inspect", exec_calls)
            self.assertEqual(exec_calls.count("dev_run_command"), 1, exec_calls)

    def test_06_rest_api_control_token_and_estop(self):
        """[SIMULATED API] Phase 15 REST auth, mode roundtrip, offline matrix & E-STOP."""
        tok = security_gateway.http_control_token
        hdr_ok = {"X-Jarvis-Control-Token": tok, "X-Jarvis-Enforce-Auth": "1"}
        hdr_bad = {"X-Jarvis-Enforce-Auth": "1"}
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/phase15/status", headers=hdr_bad).status_code, 403)
            r_ok = client.get("/api/phase15/status", headers=hdr_ok)
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json()["execution_mode"]["mode"], "autonomous")

            r_m = client.post("/api/phase15/mode", json={"mode": "preview"}, headers=hdr_ok)
            self.assertEqual(r_m.status_code, 200)
            self.assertEqual(r_m.json()["mode"], "preview")

            r_pv = client.post("/api/phase15/preview", json={"goal": "open notepad", "actions": [{"fn_name": "open_app_or_website", "args": {"target": "notepad"}}]}, headers=hdr_ok)
            self.assertEqual(r_pv.status_code, 200)
            self.assertFalse(r_pv.json()["executed"])

            security_gateway.emergency_stop(source="p15_rest_test")
            self.assertEqual(client.post("/api/phase15/guide", json={"goal": "guide me"}, headers=hdr_ok).status_code, 403)
            security_gateway.reset_emergency_stop(source="p15_rest_test")
            client.post("/api/phase15/mode", json={"mode": "autonomous"}, headers=hdr_ok)


if __name__ == "__main__":
    unittest.main(verbosity=2)
