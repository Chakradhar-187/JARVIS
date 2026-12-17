"""Targeted Phase 11 Reliability, Process Cleanup, Quota Failover, Security Boundary & Active Cancellation Tests."""

from __future__ import annotations

import functools
import http.server
import socket
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.phase6.agent_engine import DevTaskState, dev_manager  # noqa: E402
from app.phase6.process_manager import managed_process_manager  # noqa: E402
from app.phase10.router import model_router  # noqa: E402
from app.phase11.browser_agent import browser_agent  # noqa: E402
from app.phase11.computer_agent import computer_agent  # noqa: E402
from app.security.file_policy import register_approved_dev_root  # noqa: E402
from app.security.gateway import security_gateway  # noqa: E402
from app.services.gemini_service import (  # noqa: E402
    _DEGRADED_MODELS,
    _HARD_SKIP_MODELS,
    gemini_service,
    get_ordered_models,
    is_model_hard_skipped,
    record_model_error,
)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", int(port))) == 0


def test_1_server_cleanup_on_timeout_failure_and_cancel() -> None:
    ws_dir = Path(tempfile.mkdtemp(prefix="p11_srv_clean_"))
    ok_r, _, proj = register_approved_dev_root(ws_dir)
    assert ok_r
    (proj / "srv.py").write_text(
        "import http.server, socketserver\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
        "    def log_message(self, *a): pass\n"
        "with socketserver.TCPServer(('127.0.0.1', 0), H) as d:\n"
        "    pass\n",
        encoding="utf-8",
    )
    # Use a real Node HTTP server inside Zero-Cap AppContainer bridged via Named Pipe
    (proj / "srv.js").write_text(
        "const http = require('http');\n"
        "const s = http.createServer((req, res) => { res.writeHead(200); res.end('ALIVE'); });\n"
        "s.listen(Number(process.env.PORT || 5199), '127.0.0.1');\n",
        encoding="utf-8",
    )

    try:
        # 1A. Explicit owner cleanup when a task starts a server and fails/times out
        port = managed_process_manager.find_free_port(5210)
        start = managed_process_manager.start_server(
            "owned-test",
            "node",
            ["srv.js"],
            proj,
            port=port,
            health_path="/",
            project_root=proj,
            owner_task_id="dev_owned_fail",
            ready_timeout_sec=10.0,
        )
        assert start.get("success") is True, f"Failed to start test server: {start}"
        assert _port_open(port), "Expected AppContainer proxy port listening"

        # Simulate task failure cleanup via stop_servers_for_owner
        stopped = managed_process_manager.stop_servers_for_owner(task_id="dev_owned_fail")
        assert stopped == 1, f"Expected 1 stopped owned server, got {stopped}"
        time.sleep(0.3)
        assert not _port_open(port), f"Proxy port {port} stayed bound after cleanup!"

        # 1B. Coding agent wall-clock timeout stops owned servers & closes cleanly without infinite retries
        port2 = managed_process_manager.find_free_port(5215)
        start2 = managed_process_manager.start_server(
            "timeout-owned",
            "node",
            ["srv.js"],
            proj,
            port=port2,
            health_path="/",
            project_root=proj,
            owner_task_id="dummy_before",
            ready_timeout_sec=10.0,
        )
        assert start2.get("success") is True
        # Start task inside the SAME workspace with tiny 1.5s wall timeout while simulating rate-limit hangs
        with patch.object(gemini_service.client.models, "generate_content", side_effect=RuntimeError("504 DEADLINE_EXCEEDED")) if gemini_service.client else patch("app.services.gemini_service.gemini_service.is_available", False):
            t_res = dev_manager.run_task_sync(
                "Create index.js and start server",
                explicit_workspace_path=str(proj),
                max_turns=3,
                max_wall_time_sec=1.5,
                auto_wait_approval=False,
            )
        assert t_res.status in ("failed", "cancelled"), f"Expected failed/cancelled on timeout/provider failure, got {t_res.status}"
        # Owned server inside proj MUST have been cleaned up automatically by finally:
        assert not _port_open(port2), f"Leaked server port {port2} after failed/timed-out agent run!"
        assert len(managed_process_manager.list_servers()) == 0
    finally:
        managed_process_manager.stop_all()
        import shutil
        shutil.rmtree(ws_dir, ignore_errors=True)

    print("[PASS] Test 1: Timed-out & failed autonomous tasks reliably terminate owned AppContainer servers and release ports.")


def test_2_gemini_quota_and_timeout_failover() -> None:
    snap_deg = dict(_DEGRADED_MODELS)
    snap_hard = dict(_HARD_SKIP_MODELS)
    try:
        m_test = "gemini-3.8-flash-synthetic"
        w_timeout = record_model_error(m_test, RuntimeError("504 DEADLINE_EXCEEDED timed out"))
        assert w_timeout >= 300.0
        assert is_model_hard_skipped(m_test) is True
        ordered = get_ordered_models(m_test, include_hard_skipped=False)
        assert m_test not in ordered, "Hard-skipped 504 model must NOT be retried in ordered candidates!"

        m_daily = "gemini-3-flash-daily-synthetic"
        w_daily = record_model_error(
            m_daily,
            RuntimeError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel-FreeTier free_tier_requests"),
        )
        assert w_daily >= 1800.0
        assert is_model_hard_skipped(m_daily) is True
        routed = model_router.get_ordered_models_for_task("Build FastAPI backend", "gemini")
        assert m_daily not in routed and m_test not in routed
    finally:
        _DEGRADED_MODELS.clear()
        _DEGRADED_MODELS.update(snap_deg)
        _HARD_SKIP_MODELS.clear()
        _HARD_SKIP_MODELS.update(snap_hard)
        gemini_service.reset_cooldown()

    print("[PASS] Test 2: Gemini 429 daily quota & 504 DEADLINE_EXCEEDED hard-skip exhausted models without retry storms.")


def test_3_browser_and_desktop_security_restrictions() -> None:
    # Browser security boundaries
    for bad_url in (
        f"http://127.0.0.1:{settings.PORT}/api/automation/emergency-stop",
        f"http://localhost:{settings.PORT}/health",
        f"file:///{(BACKEND_DIR / '.env').as_posix()}",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "http://169.254.169.254/latest/meta-data",
    ):
        r = browser_agent.run(
            goal="Security boundary check",
            start_url=bad_url,
            headless=True,
            allow_localhost=True,
            scripted_actions=[],
        )
        assert r.get("blocked") is True, f"Browser did NOT block forbidden URL {bad_url!r}: {r}"

    # Browser blocked uploads (.env and outside-workspace system file)
    class _Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_a): pass

    with tempfile.TemporaryDirectory() as tmp:
        p_tmp = Path(tmp)
        (p_tmp / "up.html").write_text("<input id='f' type='file'/>", encoding="utf-8")
        with socketserver.TCPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(p_tmp))) as httpd:
            port = httpd.server_address[1]
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            try:
                for bad_file in (str(BACKEND_DIR / ".env"), r"C:\Windows\System32\drivers\etc\hosts"):
                    ur = browser_agent.run(
                        goal="Try uploading forbidden file",
                        start_url=f"http://127.0.0.1:{port}/up.html",
                        headless=True,
                        allow_localhost=True,
                        scripted_actions=[{"action": "upload", "target": "#f", "file_path": bad_file}],
                    )
                    assert ur.get("blocked") is True, f"Browser upload did NOT block {bad_file!r}: {ur}"
            finally:
                httpd.shutdown()

    # Desktop Computer Agent restrictions: shells, admin tools, AppContainer/credential targets
    for bad_bin in ("cmd", "powershell", "regedit", "python", "node", "wscript"):
        dr = computer_agent.run(
            goal=f"Launch shell {bad_bin}",
            max_steps=1,
            scripted_actions=[{"action": "launch", "target": bad_bin}],
        )
        assert dr.get("blocked") is True, f"Desktop agent did NOT block shell binary {bad_bin!r}: {dr}"

    for bad_payload in (
        r"type backend\.env",
        "icacls .jarvis_sandbox /grant Everyone:F",
        "security_gateway disable",
        "client_secret.json",
    ):
        dr2 = computer_agent.run(
            goal="Try sensitive desktop bypass",
            max_steps=1,
            scripted_actions=[{"action": "keyboard", "op": "type", "text": bad_payload}],
        )
        assert dr2.get("blocked") is True, f"Desktop agent did NOT block payload {bad_payload!r}: {dr2}"

    print("[PASS] Test 3: Browser & Desktop agents enforce URL/scheme/port, credential, workspace & shell blocks.")


def test_4_active_cancellation_and_emergency_stop() -> None:
    # 4A. Cancel ACTIVE Browser Agent mid-wait via Emergency Stop
    class _Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_a): pass

    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "idx.html").write_text("<h1>Active Browser Run</h1>", encoding="utf-8")
        with socketserver.TCPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=tmp)) as httpd:
            port = httpd.server_address[1]
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            holder = {}

            def _run_brw():
                holder["res"] = browser_agent.run(
                    goal="Active wait cancellation test",
                    start_url=f"http://127.0.0.1:{port}/idx.html",
                    headless=True,
                    allow_localhost=True,
                    scripted_actions=[{"action": "wait", "seconds": 5.0}, {"action": "wait", "seconds": 5.0}],
                )

            try:
                bt = threading.Thread(target=_run_brw, daemon=True)
                bt.start()
                time.sleep(0.9)
                security_gateway.emergency_stop(source="test_active_browser_estop")
                bt.join(timeout=12.0)
                assert not bt.is_alive(), "Browser thread did not terminate after Emergency Stop!"
                assert holder.get("res", {}).get("cancelled") is True or holder.get("res", {}).get("blocked") is True, holder
            finally:
                security_gateway.reset_emergency_stop(source="test_active_browser_estop")
                httpd.shutdown()

    # 4B. Cancel ACTIVE Desktop Agent mid-wait via Emergency Stop
    comp_holder = {}

    def _run_cmp():
        comp_holder["res"] = computer_agent.run(
            goal="Active desktop wait cancellation",
            max_steps=4,
            scripted_actions=[{"action": "wait", "seconds": 4.0}, {"action": "wait", "seconds": 4.0}],
        )

    ct = threading.Thread(target=_run_cmp, daemon=True)
    ct.start()
    time.sleep(0.6)
    security_gateway.emergency_stop(source="test_active_desktop_estop")
    try:
        ct.join(timeout=10.0)
        assert not ct.is_alive(), "Desktop agent thread did not halt after Emergency Stop!"
        assert comp_holder.get("res", {}).get("cancelled") is True or comp_holder.get("res", {}).get("blocked") is True, comp_holder
    finally:
        security_gateway.reset_emergency_stop(source="test_active_desktop_estop")

    # 4C. Cancel ACTIVE Coding Task + AppContainer server cleanly via Emergency Stop
    ws_dir = Path(tempfile.mkdtemp(prefix="p11_estop_code_"))
    ok_r, _, proj = register_approved_dev_root(ws_dir)
    assert ok_r
    (proj / "srv.js").write_text(
        "const http = require('http');\n"
        "http.createServer((_q, r) => r.end('ok')).listen(Number(process.env.PORT || 5222), '127.0.0.1');\n",
        encoding="utf-8",
    )
    try:
        with TestClient(app) as client:
            port_c = managed_process_manager.find_free_port(5222)
            with patch("app.phase6.agent_engine.AutonomousSoftwareAgent._plan_project", side_effect=lambda *a, **k: (time.sleep(0.4) or {"stack": ["node"]})):
                bg = dev_manager.start_task_background("Keep working briefly", explicit_workspace_path=str(proj), max_turns=2)
                srv_c = managed_process_manager.start_server(
                    "active-code-srv", "node", ["srv.js"], proj, port=port_c, project_root=proj, owner_task_id=bg.id, ready_timeout_sec=10.0
                )
                assert srv_c.get("success") is True and _port_open(port_c)
                est = client.post("/api/automation/emergency-stop")
                assert est.status_code == 200
                time.sleep(1.0)
                t_info = dev_manager.get_task(bg.id)
                assert t_info["status"] == "cancelled", f"Expected active coding task cancelled, got {t_info}"
                assert not _port_open(port_c), f"Server port {port_c} stayed open after Emergency Stop!"
                assert len(managed_process_manager.list_servers()) == 0
                client.post("/api/automation/reset-emergency-stop")
    finally:
        security_gateway.reset_emergency_stop(source="test_active_code_cleanup")
        managed_process_manager.stop_all()
        import shutil
        shutil.rmtree(ws_dir, ignore_errors=True)

    print("[PASS] Test 4: Active Browser, Desktop & Coding tasks + servers abort & release cleanly on Emergency Stop.")


if __name__ == "__main__":
    print("=== JARVIS Phase 11 Targeted Reliability & Security Suite ===")
    test_1_server_cleanup_on_timeout_failure_and_cancel()
    test_2_gemini_quota_and_timeout_failover()
    test_3_browser_and_desktop_security_restrictions()
    test_4_active_cancellation_and_emergency_stop()
    print("=== ALL 4 RELIABILITY CHECKS PASSED CLEANLY ===")
