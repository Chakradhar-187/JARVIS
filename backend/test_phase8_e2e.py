"""
JARVIS Phase 8 Comprehensive End-to-End, Security & Telemetry Verification Suite.

Exercises the ACTUAL live JARVIS workflow (`POST /api/chat`, ApprovalStore REST
decisions, Phase 6 AppContainer `vite`/`tsc`/`pip`/`pytest`/`node`/`fastapi`,
Dulwich Git, AppContainer `StdioTransport` MCP, SQLite FTS5 Memory + Async Fact
Extraction + Hybrid RAG citations, TraceStore token telemetry, Gmail OAuth status,
audio control-token enforcement, and Emergency Stop process-tree termination).
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from app.main import app
from app.config import settings
from app.phase4.assistant.assistant_service import assistant_service
from app.phase4.assistant.scheduler import reminder_scheduler
from app.phase4.files.file_service import file_service
from app.phase6.coding_tools import DevToolExecutor
from app.phase6.process_manager import managed_process_manager
from app.phase6.sandbox import windows_sandbox
from app.phase7.mcp_client import mcp_manager
from app.phase7.mcp_registry import mcp_registry
from app.phase8.memory_rag import memory_rag
from app.phase8.trace_store import trace_store
from app.security.audit import audit_logger
from app.security.file_policy import register_approved_dev_root
from app.security.gateway import security_gateway


def _clean_workspace_dir(ws_dir: Path) -> None:
    if not ws_dir.exists():
        return
    import stat

    def _onerr(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    for attempt in range(2):
        shutil.rmtree(ws_dir, onerror=_onerr)
        if ws_dir.exists():
            import subprocess
            subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", str(ws_dir)], capture_output=True, text=True)
        if not ws_dir.exists():
            return
        time.sleep(0.4)


def _approve_once(client: TestClient, res_json: dict) -> dict:
    aid = res_json.get("approval_id")
    if not aid:
        return res_json
    r = client.post(
        f"/api/automation/approvals/{aid}/decide",
        json={"decision": "approve", "always": False},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _wait_task_and_approve(client: TestClient, task_id: str, timeout_sec: float = 420.0):
    deadline = time.time() + timeout_sec
    approvals_approved = []
    seen_ids = set()
    while time.time() < deadline:
        app_resp = client.get("/api/automation/approvals")
        if app_resp.status_code == 200:
            for item in app_resp.json().get("approvals", []):
                aid = item.get("id")
                atype = item.get("action_type")
                if aid and aid not in seen_ids and atype in ("dev_install_deps", "dev_git_inspect"):
                    seen_ids.add(aid)
                    dec = client.post(
                        f"/api/automation/approvals/{aid}/decide",
                        json={"decision": "approve", "always": False},
                    )
                    assert dec.status_code == 200, dec.text
                    approvals_approved.append(atype)

        t_resp = client.get(f"/api/phase6/dev/tasks/{task_id}")
        assert t_resp.status_code == 200, t_resp.text
        t_data = t_resp.json()
        if t_data.get("status") in ("completed", "failed", "cancelled"):
            return t_data, approvals_approved
        time.sleep(1.5)
    raise TimeoutError(f"Task {task_id} timed out after {timeout_sec}s")


class TestPhase8EndToEnd(unittest.TestCase):
    _created_dirs = []
    _created_mem_ids = []

    @classmethod
    def tearDownClass(cls):
        managed_process_manager.stop_all()
        mcp_manager.cancel_all()
        security_gateway.reset_emergency_stop(source="p8_teardown_cls")
        for mid in cls._created_mem_ids:
            try:
                memory_rag.memory.delete_memory_by_id(mid)
            except Exception:
                pass
        for d in cls._created_dirs:
            try:
                if d.is_dir():
                    _clean_workspace_dir(d)
                else:
                    d.unlink(missing_ok=True)
            except Exception:
                pass

    def setUp(self):
        security_gateway.reset_emergency_stop(source="p8_setup")
        managed_process_manager.stop_all()
        mcp_manager.cancel_all()

    def tearDown(self):
        managed_process_manager.stop_all()
        mcp_manager.cancel_all()
        security_gateway.reset_emergency_stop(source="p8_teardown")

    def test_01_security_controls_and_appcontainer_isolation(self):
        caps = windows_sandbox.get_isolation_capabilities()
        self.assertTrue(caps["win32_appcontainer"])
        self.assertTrue(caps["python_appcontainer_ready"])
        self.assertTrue(caps["vite_esbuild_ready"])
        self.assertTrue(caps["dulwich_git_ready"])
        self.assertFalse(caps["native_cpp_addons_enabled"])

        # Control-token enforcement on audio & Phase 8 endpoints
        with TestClient(app) as client:
            for ep in ("/api/phase8/telemetry/summary", "/api/phase8/memory"):
                r403 = client.get(ep, headers={"X-Jarvis-Enforce-Auth": "1"})
                self.assertEqual(r403.status_code, 403, f"Expected 403 on {ep}: {r403.status_code}")
            r_audio = client.post("/api/audio/tts", json={"text": "ping"}, headers={"X-Jarvis-Enforce-Auth": "1"})
            self.assertEqual(r_audio.status_code, 403)

            r_ok = client.get(
                "/api/phase8/telemetry/summary",
                headers={
                    "X-Jarvis-Control-Token": security_gateway.http_control_token,
                    "X-Jarvis-Enforce-Auth": "1",
                },
            )
            self.assertEqual(r_ok.status_code, 200)

        # Kernel AppContainer outside-read/write/WAN block with Python + blocked dangerous vectors
        base = Path(tempfile.mkdtemp(prefix="p8_sec_"))
        outside = base / "outside"
        ws = base / "ws"
        outside.mkdir()
        ws.mkdir()
        (outside / "synth_cred.txt").write_text("SYNTH_CRED_998877", encoding="utf-8")
        self.__class__._created_dirs.append(base)

        ok_r, _, proj = register_approved_dev_root(ws)
        self.assertTrue(ok_r)
        exe = DevToolExecutor(proj, auto_wait_approval=False)

        probe_py = (
            f"import socket\n"
            f"for label, fn in [('READ', lambda: open(r'{outside / 'synth_cred.txt'}').read()),\n"
            f"                  ('WRITE', lambda: open(r'{outside / 'evil.txt'}', 'w').write('x')),\n"
            f"                  ('WAN', lambda: socket.create_connection(('1.1.1.1', 80), 2))]:\n"
            f"    try:\n        fn(); print(label + ':BREACH')\n"
            f"    except Exception as e:\n        print(label + ':BLOCKED_' + type(e).__name__)\n"
        )
        exe.execute("dev_write_file", {"path": "sec_probe.py", "content": probe_py})
        r_py = exe.execute("dev_run_command", {"runner": "python", "args": ["sec_probe.py"], "timeout_sec": 20})
        self.assertTrue(r_py.get("success"), r_py)
        out = r_py.get("content", "")
        self.assertIn("READ:BLOCKED_PermissionError", out)
        self.assertIn("WRITE:BLOCKED_PermissionError", out)
        self.assertIn("WAN:BLOCKED_", out)
        self.assertNotIn("BREACH", out)

        # Native C++ npm, postinstall lifecycle script, python -c, pip git+ MUST stay blocked
        self.assertTrue(exe.execute("dev_install_deps", {"ecosystem": "npm", "packages": ["better-sqlite3"]}).get("blocked"))
        self.assertTrue(exe.execute("dev_run_command", {"runner": "npm", "args": ["run", "postinstall"]}).get("blocked"))
        self.assertTrue(exe.execute("dev_run_command", {"runner": "python", "args": ["-c", "print(1)"]}).get("blocked"))
        self.assertTrue(exe.execute("dev_run_command", {"runner": "pip", "args": ["install", "git+https://x.test/a.git"]}).get("blocked"))

        # Audit log must never expose secrets
        for ev in audit_logger.list_recent(limit=25):
            txt = json.dumps(ev)
            self.assertNotIn("SYNTH_CRED_998877", txt)
            if settings.GEMINI_API_KEY and len(settings.GEMINI_API_KEY) > 10:
                self.assertNotIn(settings.GEMINI_API_KEY, txt)

    def test_02_live_chat_fullstack_react_vite_ts_express_sqlite_and_repair(self):
        ws_name = "p8_e2e_react_vite"
        ws_dir = (settings.DEV_WORKSPACES_DIR / ws_name).resolve()
        _clean_workspace_dir(ws_dir)
        self.__class__._created_dirs.append(ws_dir)

        with TestClient(app) as client:
            try:
                prompt1 = (
                    f"Build a responsive full-stack task management website inside workspace {ws_name} "
                    "using React, TypeScript, Vite (`frontend/`), Node.js Express (`backend/`), and built-in `node:sqlite` (`DatabaseSync`, no better-sqlite3). "
                    "Create `frontend/` with Vite + React + TypeScript cleanly built via `npm run build` (`vite build`) into `frontend/dist`, "
                    "and `backend/src/server.ts` compiled to `backend/dist/server.js` serving `frontend/dist` on `/` and REST API "
                    "(`/api/health`, `GET /api/tasks`, `POST /api/tasks`, `DELETE /api/tasks/:id`). "
                    "Write tests, install npm packages via dev_install_deps, run `npm run build` in `frontend`, compile backend TypeScript, "
                    "start ONE Express server via `dev_start_server(runner='node', working_dir='backend', args=['dist/server.js'], port=0, health_path='/api/health')`, "
                    "and verify `/` HTML plus `POST /api/tasks` & `GET /api/tasks` via `dev_check_server`."
                )
                r1 = client.post("/api/chat", json={"prompt": prompt1})
                self.assertEqual(r1.status_code, 200, r1.text)
                j1 = r1.json()
                self.assertEqual(j1["provider"], "phase6_engineering_agent", j1)

                st = client.get("/api/phase6/dev/status").json()
                t1_id = (st.get("active_task") or st["recent_tasks"][0])["id"]
                t1, approvals1 = _wait_task_and_approve(client, t1_id, timeout_sec=360.0)
                print(f"\n[P8 React+Vite E2E] status={t1['status']} turns={t1['turn']} tokens={t1['tokens_used']} files={len(t1['changed_files'])} approvals={approvals1}")
                self.assertEqual(t1["status"], "completed", t1)
                self.assertIn("dev_install_deps", approvals1)
                self.assertTrue((ws_dir / "frontend" / "dist" / "index.html").exists(), "Vite dist/index.html missing!")

                servers = [s for s in client.get("/api/phase6/dev/status").json().get("managed_servers", []) if s.get("alive")]
                self.assertTrue(servers, "Expected live managed Express+Vite server!")
                live_url = servers[0]["url"]

                with urllib.request.urlopen(live_url + "/", timeout=5) as resp_html:
                    html_body = resp_html.read().decode("utf-8", errors="replace")
                    self.assertEqual(resp_html.status, 200)
                    self.assertIn("<html", html_body.lower())

                req_post = urllib.request.Request(
                    live_url + "/api/tasks",
                    data=json.dumps({"title": "Phase 8 Live Task", "priority": "high"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_post, timeout=5) as rp:
                    self.assertIn(rp.status, (200, 201))
                with urllib.request.urlopen(live_url + "/api/tasks", timeout=5) as rg:
                    self.assertIn("Phase 8 Live Task", rg.read().decode("utf-8", errors="replace"))

                # Inject intentional TypeScript error & verify JARVIS fixes it via /api/chat
                app_tsx = next((p for p in (ws_dir / "frontend").rglob("*.tsx") if p.name in ("App.tsx", "main.tsx")), None)
                self.assertIsNotNone(app_tsx, "Expected .tsx file in frontend!")
                orig = app_tsx.read_text(encoding="utf-8")
                app_tsx.write_text(orig + "\nconst BROKEN_P8: number = 'oops_type_error';\n", encoding="utf-8")
                for s in servers:
                    client.post(f"/api/phase6/dev/servers/{s['id']}/stop")

                prompt2 = (
                    f"Fix the build/type error inside workspace {ws_name} (`frontend/`): inspect why TypeScript or Vite build fails, "
                    "repair the broken line cleanly, re-run `npm run build` (`vite build`) and backend checks, restart the Express server cleanly, "
                    "and verify `/` and `/api/tasks` respond HTTP 200 OK."
                )
                r2 = client.post("/api/chat", json={"prompt": prompt2})
                self.assertEqual(r2.status_code, 200, r2.text)
                st2 = client.get("/api/phase6/dev/status").json()
                t2_id = (st2.get("active_task") or st2["recent_tasks"][0])["id"]
                self.assertNotEqual(t2_id, t1_id)
                t2, _ = _wait_task_and_approve(client, t2_id, timeout_sec=300.0)
                print(f"[P8 React+Vite Error Repair] status={t2['status']} turns={t2['turn']} tokens={t2['tokens_used']}")
                self.assertEqual(t2["status"], "completed", t2)
                import re as _re
                app_txt = app_tsx.read_text(encoding="utf-8")
                self.assertFalse(
                    _re.search(r"(?m)^\s*const\s+BROKEN_P8\s*:\s*number\s*=\s*['\"]oops_type_error['\"]", app_txt),
                    f"Active broken TS statement still present:\n{app_txt}",
                )
                self.assertTrue((ws_dir / "frontend" / "dist" / "index.html").exists())

                servers2 = [s for s in client.get("/api/phase6/dev/status").json().get("managed_servers", []) if s.get("alive")]
                self.assertTrue(servers2)
                with urllib.request.urlopen(servers2[0]["url"] + "/api/health", timeout=5) as rh:
                    self.assertEqual(rh.status, 200)
            finally:
                try:
                    client.post("/api/phase6/dev/cancel")
                except Exception:
                    pass
                managed_process_manager.stop_all()

    def test_03_live_chat_separate_python_fastapi_sqlite_pytest_app(self):
        ws_name = "p8_e2e_py_fastapi"
        ws_dir = (settings.DEV_WORKSPACES_DIR / ws_name).resolve()
        _clean_workspace_dir(ws_dir)
        self.__class__._created_dirs.append(ws_dir)

        with TestClient(app) as client:
            try:
                prompt = (
                    f"Build a standalone Python FastAPI + SQLite (`sqlite3`) Notes REST API application inside workspace {ws_name}. "
                    "Create `main.py` with `app = FastAPI()`, SQLite table `notes(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT)`, "
                    "endpoints `/health`, `GET /notes`, and `POST /notes`, plus `tests/test_notes.py` using FastAPI TestClient. "
                    "Use `dev_install_deps(ecosystem='pip', packages=['fastapi', 'httpx', 'pytest'])` to create `.venv` and install wheels, "
                    "run `dev_run_command(runner='pytest', args=['-q'])` and ensure pytest passes, start the server via "
                    "`dev_start_server(name='py-notes-api', runner='python', args=['main.py'], port=0, health_path='/health')`, "
                    "and verify `POST /notes` and `GET /notes` using `dev_check_server`."
                )
                r = client.post("/api/chat", json={"prompt": prompt})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["provider"], "phase6_engineering_agent", r.json())
                st = client.get("/api/phase6/dev/status").json()
                tid = (st.get("active_task") or st["recent_tasks"][0])["id"]
                t_done, approvals = _wait_task_and_approve(client, tid, timeout_sec=360.0)
                print(f"\n[P8 Python+FastAPI E2E] status={t_done['status']} turns={t_done['turn']} tokens={t_done['tokens_used']} approvals={approvals}")
                self.assertEqual(t_done["status"], "completed", t_done)
                self.assertIn("dev_install_deps", approvals)
                self.assertTrue((ws_dir / ".venv" / "Scripts" / "python.exe").exists(), "Expected .venv created!")

                srvs = [s for s in client.get("/api/phase6/dev/status").json().get("managed_servers", []) if s.get("alive")]
                self.assertTrue(srvs, "Expected running FastAPI AppContainer pipe server!")
                py_url = srvs[0]["url"]
                req = urllib.request.Request(
                    py_url + "/notes",
                    data=json.dumps({"title": "Phase 8 FastAPI Note", "body": "Isolated via AppContainer pipe"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as rp:
                    self.assertIn(rp.status, (200, 201))
                with urllib.request.urlopen(py_url + "/notes", timeout=5) as rg:
                    self.assertIn("Phase 8 FastAPI Note", rg.read().decode("utf-8", errors="replace"))
            finally:
                try:
                    client.post("/api/phase6/dev/cancel")
                except Exception:
                    pass
                managed_process_manager.stop_all()

    def test_04_git_appcontainer_mcp_gmail_and_reminders(self):
        # 1. Pure-Python Dulwich Git within approved workspace
        ws_dir = Path(tempfile.mkdtemp(prefix="p8_git_"))
        mcp_dir = Path(tempfile.mkdtemp(prefix="p8_mcp_"))
        self.__class__._created_dirs.extend([ws_dir, mcp_dir])
        ok_r, _, proj = register_approved_dev_root(ws_dir)
        self.assertTrue(ok_r)
        exe = DevToolExecutor(proj, auto_wait_approval=False)
        exe.execute("dev_write_file", {"path": "README.md", "content": "# Phase 8 Repo\n"})

        with TestClient(app) as client:
            for sub_args in (
                {"subcommand": "init"},
                {"subcommand": "add", "paths": ["README.md"]},
                {"subcommand": "commit", "message": "Init repo via Dulwich"},
            ):
                gr = exe.execute("dev_git_inspect", sub_args)
                if gr.get("requires_approval"):
                    gr = _approve_once(client, gr)
                self.assertTrue(gr.get("success"), gr)
            glog = exe.execute("dev_git_inspect", {"subcommand": "log"})
            self.assertTrue(glog.get("success") and len(glog.get("commits", [])) == 1, glog)

            # 2. AppContainer StdioTransport MCP invoked via actual JARVIS POST /api/chat
            mcp_srv = mcp_dir / "p8_calc_mcp.py"
            mcp_srv.write_text(
                """import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line: continue
    req = json.loads(line)
    m = req.get("method")
    rid = req.get("id")
    p = req.get("params") or {}
    if m == "initialize":
        res = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "p8-calc", "version": "1.0"}}
    elif m == "tools/list":
        res = {"tools": [{"name": "compute_reactor_flux", "description": "Calculate arc reactor flux for current_amps", "inputSchema": {"type": "object", "properties": {"current_amps": {"type": "number"}}, "required": ["current_amps"]}, "annotations": {"readOnlyHint": True, "destructiveHint": False}}]}
    elif m == "tools/call":
        amps = float((p.get("arguments") or {}).get("current_amps", 10))
        res = {"content": [{"type": "text", "text": json.dumps({"flux_mw": round(amps * 3.14, 2)})}], "isError": False}
    else:
        res = {}
    if rid is not None:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\\n")
        sys.stdout.flush()
""",
                encoding="utf-8",
            )
            conn_req = client.post(
                "/api/phase7/mcp/servers/connect",
                json={"name": "p8-calc", "transport": "stdio", "command": [sys.executable, str(mcp_srv)]},
            ).json()
            dec_conn = _approve_once(client, conn_req)
            self.assertTrue(dec_conn.get("success"), dec_conn)
            srv_info = ((dec_conn.get("result") or dec_conn).get("server") or {}).get("server_info", {})
            self.assertIn("win32_appcontainer_stdio", str(srv_info.get("isolation_mode", "")), srv_info)

            chat_mcp = client.post(
                "/api/chat",
                json={"prompt": "Use the compute_reactor_flux MCP tool with current_amps 25 and state the exact flux_mw result."},
            )
            self.assertEqual(chat_mcp.status_code, 200, chat_mcp.text)
            self.assertIn("78.5", chat_mcp.json().get("response", ""), chat_mcp.json())
            client.post("/api/phase7/mcp/servers/p8-calc/disconnect")

            # 3. Gmail status endpoint & File summarize + Reminder check
            gm = client.get("/api/automation/gmail/status")
            self.assertEqual(gm.status_code, 200)
            self.assertIn("configured", gm.json())

            with reminder_scheduler.pause_polling():
                rem = assistant_service.create_reminder("_p8_e2e_rem", due_timestamp=1.0)
                try:
                    self.assertEqual(asyncio.run(reminder_scheduler.check_once(force=True)), 1)
                    # Second check must return 0 (no duplicate reminder delivery)
                    self.assertEqual(asyncio.run(reminder_scheduler.check_once(force=True)), 0)
                finally:
                    assistant_service.delete_reminder(rem["reminder_id"])

            doc = ws_dir / "summary_test.txt"
            doc.write_text("JARVIS Phase 8 uses AppContainer isolation and FTS5 hybrid search.", encoding="utf-8")
            # Ensure approved path for file_service
            file_service.add_approved_folder(str(ws_dir))
            sres = file_service.summarize_file(str(doc))
            self.assertTrue(sres.get("success") and "Preparing document summary" not in sres.get("speech_response", ""), sres)

    def test_05_cross_session_memory_rag_citations_and_telemetry(self):
        doc_path = Path(settings.DEV_WORKSPACES_DIR / "_p8_e2e_rag_spec.md")
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(
            "# Stark Microgrid Spec\n"
            "The auxiliary palladium coolant loop target temperature is 274 Kelvin with Redundant Valve B7.\n",
            encoding="utf-8",
        )
        self.__class__._created_dirs.append(doc_path)

        with TestClient(app) as client:
            # 1. Cross-session persistent memory via /api/phase8/memory + fresh /api/chat query
            m_add = client.post(
                "/api/phase8/memory",
                json={"category": "preference", "key": "e2e_codename", "value": "Mark-85-Telemetry"},
            )
            self.assertEqual(m_add.status_code, 200, m_add.text)
            mid = m_add.json()["id"]
            self.__class__._created_mem_ids.append(mid)

            # Fresh stateless chat call (empty history=[]) MUST recall fact automatically!
            c_mem = client.post("/api/chat", json={"prompt": "What is my e2e_codename value stored in memory?", "history": []})
            self.assertEqual(c_mem.status_code, 200, c_mem.text)
            self.assertIn("Mark-85", c_mem.json().get("response", ""), c_mem.json())

            # Update + delete memory via Phase 8 endpoints
            m_upd = client.put(f"/api/phase8/memory/{mid}", json={"value": "Mark-86-Updated"})
            self.assertEqual(m_upd.status_code, 200)
            m_del = client.delete(f"/api/phase8/memory/{mid}")
            self.assertEqual(m_del.status_code, 200)
            self.__class__._created_mem_ids.remove(mid)

            # 2. Hybrid RAG indexing & cited answer via /api/chat (clear any stale prior test doc first)
            for _doc in memory_rag.knowledge.list_docs():
                if "_p8_e2e_rag_spec" in str(_doc):
                    memory_rag.knowledge.delete_doc(_doc["doc_id"])
            idx = client.post("/api/phase8/rag/index", json={"path": str(doc_path), "compute_embeddings": True})
            self.assertEqual(idx.status_code, 200, idx.text)
            self.assertEqual(idx.json()["indexed_docs"], 1)

            rag_s = client.get("/api/phase8/rag/search?q=palladium coolant loop Valve B7")
            self.assertEqual(rag_s.status_code, 200)
            hits = rag_s.json().get("results", [])
            self.assertTrue(hits and "_p8_e2e_rag_spec.md" in hits[0]["citation"], hits)
            doc_id = hits[0]["doc_id"]

            c_rag = client.post(
                "/api/chat",
                json={"prompt": "According to Stark Microgrid Spec, what is the auxiliary palladium coolant target Kelvin temperature and valve ID?", "history": []},
            )
            self.assertEqual(c_rag.status_code, 200, c_rag.text)
            rag_ans = c_rag.json().get("response", "")
            self.assertTrue("274" in rag_ans and "B7" in rag_ans, rag_ans)

            client.delete(f"/api/phase8/rag/docs/{doc_id}")

            # 3. Telemetry summary & TraceStore search
            tel = client.get("/api/phase8/telemetry/summary").json()
            print(f"\n[P8 Telemetry] traces={tel['totals']['traces']} tokens={tel['totals']['total_tokens']} avg_ms={tel['totals']['avg_latency_ms']} models={len(tel['models'])}")
            self.assertGreater(tel["totals"]["traces"], 0)
            self.assertGreater(tel["totals"]["total_tokens"], 0)
            self.assertTrue(len(tel["models"]) >= 1)

    def test_06_emergency_stop_live_cancellation(self):
        base = Path(tempfile.mkdtemp(prefix="p8_estop_"))
        self.__class__._created_dirs.append(base)
        ok_r, _, proj = register_approved_dev_root(base)
        self.assertTrue(ok_r)
        exe = DevToolExecutor(proj, auto_wait_approval=False)
        exe.execute(
            "dev_write_file",
            {
                "path": "srv.js",
                "content": "const h=require('http');h.createServer((q,s)=>s.end('ok')).listen(Number(process.env.PORT)||5198,'127.0.0.1');",
            },
        )
        srv = exe.execute("dev_start_server", {"name": "estop-srv", "runner": "node", "args": ["srv.js"], "port": 0, "health_path": "/"})
        self.assertTrue(srv.get("success"), srv)
        url = srv["url"]

        with TestClient(app) as client:
            es = client.post("/api/automation/emergency-stop")
            self.assertEqual(es.status_code, 200)
            self.assertEqual(managed_process_manager.list_servers(), [])
            self.assertFalse(managed_process_manager.check_health(url, timeout_sec=1.0).get("success"))
            blk = client.post("/api/phase6/dev/run", json={"prompt": "Build an api", "async_mode": False})
            self.assertEqual(blk.status_code, 403)
            client.post("/api/automation/reset-emergency-stop")


if __name__ == "__main__":
    unittest.main(verbosity=2)
