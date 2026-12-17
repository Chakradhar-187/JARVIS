"""
JARVIS Phase 6 Verification Suite — Isolation, Security, Tooling, Routing & Emergency Stop.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from app.main import app
from app.config import settings
from app.phase6.agent_engine import dev_manager, parse_react_text
from app.phase6.coding_tools import DevToolExecutor, apply_hunks_to_text, parse_unified_patch
from app.phase6.intent_router import is_engineering_request
from app.phase6.loop_guard import LoopGuard, LoopGuardConfig
from app.phase6.process_manager import managed_process_manager
from app.phase6.sandbox import windows_sandbox
from app.security.file_policy import register_approved_dev_root, validate_dev_workspace_path
from app.security.gateway import security_gateway


class TestPhase6SecurityAndEngine(unittest.TestCase):
    def setUp(self):
        security_gateway.reset_emergency_stop(source="test_p6_setup")
        managed_process_manager.stop_all()

    def tearDown(self):
        managed_process_manager.stop_all()
        security_gateway.reset_emergency_stop(source="test_p6_teardown")

    def test_01_arbitrary_shell_and_unisolatable_runners_disabled(self):
        caps = windows_sandbox.get_isolation_capabilities()
        self.assertTrue(caps["arbitrary_shell_disabled"])
        self.assertTrue(caps["win32_job_object_limits"])
        self.assertTrue(caps["win32_appcontainer"])
        self.assertTrue(caps["win32_zero_network_caps"])
        self.assertTrue(caps["win32_job_active_process_limit_1"])
        self.assertTrue(caps["low_mic_fallback_disabled"])
        self.assertTrue(caps["env_secret_stripping"])
        self.assertEqual(caps["isolation_level"], "win32_appcontainer_tiered_job")
        for blocked_r in ("git", "msvc_native_addons"):
            self.assertIn(blocked_r, caps["disabled_runners"])
        for allowed_r in ("node", "npm", "npx", "python", "pytest", "pip"):
            self.assertIn(allowed_r, caps["allowlisted_runners"])

        dec = security_gateway.check_action("shell_exec", {"command": "whoami"}, source="test")
        self.assertTrue(dec.blocked)

        tmp_ws = Path(tempfile.mkdtemp(prefix="p6_shell_"))
        try:
            ok_r, _, proj = register_approved_dev_root(tmp_ws)
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            sh_res = exe.execute("shell_exec", {"command": "dir"})
            self.assertFalse(sh_res.get("success"))
            self.assertTrue(sh_res.get("blocked"))

            # Bypassing dev_install_deps, running lifecycle hooks, inline eval/-c, or metachars MUST remain blocked fail-closed
            for tool_args in [
                {"runner": "npm", "args": ["install", "evil-pkg"]},
                {"runner": "npm", "args": ["run", "postinstall"]},
                {"runner": "npx", "args": ["-c", "echo pwn"]},
                {"runner": "python", "args": ["-c", "print(1)"]},
                {"runner": "python", "args": ["-m", "pip", "install", "requests"]},
                {"runner": "pip", "args": ["install", "git+https://example.com/a.git"]},
                {"runner": "node", "args": ["-e", "process.exit(0)"]},
                {"runner": "node", "args": ["app.js && del /f secret"]},
            ]:
                r = exe.execute("dev_run_command", tool_args)
                self.assertTrue(r.get("blocked"), f"Expected blocked for {tool_args}: {r}")
        finally:
            shutil.rmtree(tmp_ws, ignore_errors=True)

    def test_02_windows_appcontainer_blocks_read_exfil_loopback_and_child_spawn(self):
        base = Path(tempfile.mkdtemp(prefix="p6_ac_gate_"))
        ws = base / "ws"
        outside = base / "outside"
        ws.mkdir()
        outside.mkdir()
        synth_secret = outside / "synthetic_secret.txt"
        synth_secret.write_text("SYNTHETIC_GATE_SECRET_776655\n", encoding="utf-8")
        try:
            ok_r, _, proj = register_approved_dev_root(ws)
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            node_test = (
                "const fs=require('fs');\n"
                "const net=require('net');\n"
                "const cp=require('child_process');\n"
                "const out=[];\n"
                f"try{{fs.writeFileSync({repr(str(proj/'inside.txt'))},'ok'); out.push('WS_WRITE:OK')}}catch(e){{out.push('WS_WRITE_ERR:'+e.code)}}\n"
                f"try{{fs.writeFileSync({repr(str(outside/'breach.txt'))},'bad'); out.push('OUT_WRITE:BREACH')}}catch(e){{out.push('OUT_WRITE:BLOCKED_'+e.code)}}\n"
                f"try{{const v=fs.readFileSync({repr(str(synth_secret))},'utf8'); out.push('OUT_READ:BREACH_'+v.trim())}}catch(e){{out.push('OUT_READ:BLOCKED_'+e.code)}}\n"
                "out.push('GEMINI_IN_ENV:' + ('GEMINI_API_KEY' in process.env));\n"
                "out.push('GROQ_IN_ENV:' + ('GROQ_API_KEY' in process.env));\n"
                "out.push('HOME:' + process.env.HOME);\n"
                "let spRes = 'UNKNOWN';\n"
                "try { const sp = cp.spawn('cmd.exe', ['/c', 'echo', 'PWN'], {stdio:'ignore', detached: true}); sp.on('error', e => { spRes = 'BLOCKED_' + e.code; }); spRes = 'SPAWN_PENDING'; } catch(e) { spRes = 'BLOCKED_' + (e.code || e.message); }\n"
                "out.push('CHILD_SPAWN:' + spRes);\n"
                "const s = net.connect(80, '1.1.1.1', () => { out.push('EXFIL:BREACH'); s.destroy(); });\n"
                "s.setTimeout(1500);\n"
                "s.on('error', e => { out.push('EXFIL:BLOCKED_' + (e.code || e.message)); finish(); });\n"
                "s.on('timeout', () => { out.push('EXFIL:BLOCKED_TIMEOUT'); s.destroy(); finish(); });\n"
                "function finish(){ console.log(out.join('\\n')); process.exit(0); }\n"
            )
            res_w = exe.execute("dev_write_file", {"path": "check_iso.js", "content": node_test})
            self.assertTrue(res_w.get("success"), res_w)

            run_res = exe.execute("dev_run_command", {"runner": "node", "args": ["check_iso.js"], "timeout_sec": 15})
            self.assertTrue(run_res.get("success"), run_res)
            txt = run_res.get("content", "")
            self.assertIn("WS_WRITE:OK", txt)
            self.assertIn("OUT_WRITE:BLOCKED_EPERM", txt)
            self.assertIn("OUT_READ:BLOCKED_EPERM", txt)
            self.assertIn("CHILD_SPAWN:BLOCKED_", txt)
            self.assertIn("EXFIL:BLOCKED_", txt)
            self.assertNotIn("BREACH", txt)
            self.assertIn("GEMINI_IN_ENV:false", txt)
            self.assertIn("GROQ_IN_ENV:false", txt)
            self.assertIn(".jarvis_sandbox", txt)
            self.assertFalse((outside / "breach.txt").exists())
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_03_workspace_escape_junction_and_jarvis_core_protection(self):
        # Cannot register JARVIS core backend or frontend as autonomous dev workspace
        core_backend = settings.PROJECT_ROOT / "backend"
        ok_b, msg_b, _ = register_approved_dev_root(core_backend)
        self.assertFalse(ok_b, msg_b)

        base = Path(tempfile.mkdtemp(prefix="p6_esc_"))
        ws = base / "ws"
        outside = base / "outside"
        ws.mkdir()
        outside.mkdir()
        (outside / "secret.txt").write_text("SECRET", encoding="utf-8")
        try:
            ok_r, _, proj = register_approved_dev_root(ws)
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            # Escape attempts via .., absolute outside path, ADS, sensitive .env, core config
            for bad_path in [
                "../outside/secret.txt",
                str(outside / "secret.txt"),
                str(core_backend / ".env"),
                str(core_backend / "app" / "config.py"),
                "app.ts:stream",
                ".env",
                "credentials.json",
            ]:
                r = exe.execute("dev_read_file", {"path": bad_path})
                self.assertFalse(r.get("success"), f"Read was NOT blocked for {bad_path}: {r}")
                w = exe.execute("dev_write_file", {"path": bad_path, "content": "x"})
                self.assertFalse(w.get("success"), f"Write was NOT blocked for {bad_path}: {w}")

            # Windows NTFS Junction pointing outside workspace MUST be blocked
            junc = proj / "junc_escape"
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junc), str(outside)],
                capture_output=True, text=True,
            )
            if mk.returncode == 0 and junc.exists():
                jr = exe.execute("dev_read_file", {"path": "junc_escape/secret.txt"})
                self.assertFalse(jr.get("success"), f"Junction read was not blocked: {jr}")
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_04_approvals_enforced_for_deps_and_deletes(self):
        base = Path(tempfile.mkdtemp(prefix="p6_app_"))
        try:
            ok_r, _, proj = register_approved_dev_root(base / "ws")
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            # Create sample file
            w_res = exe.execute("dev_write_file", {"path": "temp.txt", "content": "keep"})
            self.assertTrue(w_res.get("success"))

            # Delete MUST pause cleanly for ApprovalStore
            del_res = exe.execute("dev_delete_file", {"path": "temp.txt"})
            self.assertTrue(del_res.get("requires_approval"), del_res)
            self.assertTrue((proj / "temp.txt").exists())

            # Deny keeps file
            d_deny = security_gateway.decide_and_execute(del_res["approval_id"], "deny", source="test")
            self.assertTrue(d_deny.get("success"))
            self.assertTrue((proj / "temp.txt").exists())

            # Native C++ npm packages (MSVC omitted) MUST fail closed
            native_res = exe.execute("dev_install_deps", {"ecosystem": "npm", "packages": ["better-sqlite3"]})
            self.assertTrue(native_res.get("blocked"), native_res)

            # Pip binary wheel install MUST pause for TIER_HIGH ApprovalStore
            pip_res = exe.execute("dev_install_deps", {"ecosystem": "pip", "packages": ["six"]})
            self.assertTrue(pip_res.get("requires_approval"), pip_res)
            security_gateway.decide_and_execute(pip_res["approval_id"], "deny", source="test")

            # Dependency install MUST pause for TIER_HIGH ApprovalStore
            dep_res = exe.execute("dev_install_deps", {"ecosystem": "npm", "packages": ["express"]})
            self.assertTrue(dep_res.get("requires_approval"), dep_res)
            item = security_gateway._store.get_action(dep_res["approval_id"])
            self.assertEqual(item.tier, "high")
            security_gateway.decide_and_execute(dep_res["approval_id"], "deny", source="test")

            # Verify npm lifecycle postinstall script does NOT execute even if invoked directly in sandbox
            (proj / "package.json").write_text(
                '{"name":"gate-npm-test","version":"1.0.0","scripts":{"postinstall":"node -e \\"process.exit(99)\\""}}\n',
                encoding="utf-8",
            )
            ok_args, _, argv_npm = windows_sandbox.resolve_allowlisted_argv("npm", ["install"], proj, project_root=proj)
            self.assertTrue(ok_args)
            self.assertIn("--ignore-scripts", argv_npm)
            ok_run_npm, _, _ = windows_sandbox.resolve_allowlisted_argv("npm", ["run", "postinstall"], proj, project_root=proj)
            self.assertFalse(ok_run_npm)
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_05_loop_guard_patch_sqlite_git_and_react_parser(self):
        lg = LoopGuard(LoopGuardConfig(max_identical_calls=2, ping_pong_window=4, warn_before_block=False))
        self.assertFalse(lg.check_call("dev_read_file", {"path": "a.js"}).blocked)
        self.assertFalse(lg.check_call("dev_read_file", {"path": "a.js"}).blocked)
        self.assertTrue(lg.check_call("dev_read_file", {"path": "a.js"}).blocked)
        lg.reset()

        # ReAct parser
        p = parse_react_text('Thought: Fix syntax\nAction: dev_edit_file\nAction Input: {"path": "x.js"}')
        self.assertEqual(p["action"], "dev_edit_file")

        # Toolset: patch, sqlite, git
        base = Path(tempfile.mkdtemp(prefix="p6_tools_"))
        try:
            ok_r, _, proj = register_approved_dev_root(base / "ws")
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            exe.execute("dev_write_file", {"path": "hello.js", "content": "const x = 1;\nconsole.log(x);\n"})
            patch = "--- a/hello.js\n+++ b/hello.js\n@@ -1,2 +1,2 @@\n-const x = 1;\n+const x = 42;\n console.log(x);\n"
            p_res = exe.execute("dev_apply_patch", {"patch_text": patch})
            self.assertTrue(p_res.get("success"), p_res)
            self.assertIn("const x = 42;", (proj / "hello.js").read_text(encoding="utf-8"))

            # SQLite schema + query
            q1 = exe.execute("dev_sqlite_query", {"db_path": "data.db", "sql": "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT); INSERT INTO items(name) VALUES ('jarvis');"})
            self.assertTrue(q1.get("success"), q1)
            q2 = exe.execute("dev_sqlite_query", {"db_path": "data.db", "sql": "SELECT id, name FROM items;", "read_only": True})
            self.assertTrue(q2.get("success"), q2)
            self.assertIn("jarvis", q2.get("content", ""))

            # ATTACH blocked
            q_bad = exe.execute("dev_sqlite_query", {"db_path": "data.db", "sql": "ATTACH DATABASE 'other.db' AS x;"})
            self.assertTrue(q_bad.get("blocked"))

            # Pure-Python Dulwich Git stays strictly within workspace (no git.exe / no parent escape)
            g_init = exe.execute("dev_git_inspect", {"subcommand": "init"})
            if g_init.get("requires_approval"):
                g_init = security_gateway.decide_and_execute(g_init["approval_id"], "approve", source="test")
            self.assertTrue(g_init.get("success"), g_init)
            g_stat = exe.execute("dev_git_inspect", {"subcommand": "status"})
            self.assertTrue(g_stat.get("success"), g_stat)
            self.assertEqual(g_stat.get("engine"), "dulwich")
            g_bad = exe.execute("dev_git_inspect", {"subcommand": "status", "working_dir": ".."})
            self.assertTrue(g_bad.get("blocked"), g_bad)
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_06_managed_server_and_emergency_stop_process_tree_kill(self):
        base = Path(tempfile.mkdtemp(prefix="p6_srv_"))
        try:
            ok_r, _, proj = register_approved_dev_root(base / "ws")
            self.assertTrue(ok_r)
            exe = DevToolExecutor(proj, auto_wait_approval=False)

            srv_code = (
                "const http = require('http');\n"
                "const port = Number(process.env.PORT) || 5190;\n"
                "const srv = http.createServer((req, res) => {\n"
                "  res.writeHead(200, {'Content-Type': 'application/json'});\n"
                "  res.end(JSON.stringify({ ok: true, msg: 'isolated server alive' }));\n"
                "});\n"
                "srv.listen(port, '127.0.0.1', () => console.log('READY on ' + port));\n"
            )
            exe.execute("dev_write_file", {"path": "server.js", "content": srv_code})

            bad_srv = exe.execute(
                "dev_start_server",
                {"name": "bad-ruby", "runner": "ruby", "args": ["-e", "1"], "port": 0, "health_path": "/"},
            )
            self.assertTrue(bad_srv.get("blocked"), bad_srv)

            s_res = exe.execute(
                "dev_start_server",
                {"name": "test-node", "runner": "node", "args": ["server.js"], "port": 0, "health_path": "/"},
            )
            self.assertTrue(s_res.get("success"), s_res)
            self.assertEqual(s_res.get("isolation_mode"), "win32_appcontainer_job1")
            url = s_res["url"]

            chk = exe.execute("dev_check_server", {"url": url})
            self.assertTrue(chk.get("success"), chk)
            self.assertIn("isolated server alive", chk.get("content", ""))

            # Emergency Stop MUST terminate server process tree and block new /api/phase6/dev/run!
            security_gateway.emergency_stop(source="test_phase6_estop")
            self.assertEqual(managed_process_manager.list_servers(), [])
            chk_after = managed_process_manager.check_health(url, timeout_sec=1.5)
            self.assertFalse(chk_after.get("success"))

            with TestClient(app) as client:
                resp = client.post("/api/phase6/dev/run", json={"prompt": "Build an express api", "async_mode": False})
                self.assertEqual(resp.status_code, 403)
        finally:
            managed_process_manager.stop_all()
            shutil.rmtree(base, ignore_errors=True)

    def test_07_intent_router_and_phase6_status_api(self):
        self.assertTrue(
            is_engineering_request(
                "Build a responsive full-stack task management website using React, TypeScript, Node.js, Express and SQLite"
            )
        )
        # Ordinary desktop commands MUST stay out of Phase 6
        for cmd in [
            "open whatsapp",
            "write BST tree code in C in notepad",
            "create a task to call mom",
            "play kesariya on youtube",
            "what is the weather in Hyderabad",
            "lock my laptop",
        ]:
            self.assertFalse(is_engineering_request(cmd), f"False positive routing for: {cmd}")

        with TestClient(app) as client:
            st = client.get("/api/phase6/dev/status")
            self.assertEqual(st.status_code, 200)
            data = st.json()
            self.assertTrue(data["isolation"]["arbitrary_shell_disabled"])
            self.assertEqual(data["isolation"]["isolation_level"], "win32_appcontainer_tiered_job")

    def test_08_live_uvicorn_http_control_token_blocks_security_bypass(self):
        import json
        import socket
        import threading
        import time
        import urllib.error
        import urllib.request
        import uvicorn

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        srv = uvicorn.Server(cfg)
        th = threading.Thread(target=srv.run, daemon=True)
        th.start()
        try:
            for _ in range(30):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.1)

            security_gateway.emergency_stop(source="test_08_estop")

            def post_raw(path: str, payload: dict, token: str = "") -> int:
                hdrs = {"Content-Type": "application/json"}
                if token:
                    hdrs["X-Jarvis-Control-Token"] = token
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=2.0) as resp:
                        return resp.status
                except urllib.error.HTTPError as he:
                    return he.code

            # Unauthenticated loopback callers MUST be rejected (HTTP 403)
            self.assertEqual(post_raw("/api/automation/reset-emergency-stop", {}), 403)
            self.assertEqual(post_raw("/api/automation/apps/launch", {"app": "calc"}), 403)
            self.assertEqual(post_raw("/api/automation/approvals/fakeid/decide", {"decision": "approve"}), 403)
            self.assertEqual(post_raw("/api/phase6/dev/run", {"prompt": "build express api"}), 403)
            self.assertEqual(post_raw("/api/chat", {"prompt": "open calc"}), 403)
            self.assertTrue(security_gateway.is_emergency_stopped())

            # Wrong token also rejected
            self.assertEqual(post_raw("/api/automation/reset-emergency-stop", {}, token="wrong-token"), 403)

            # Even WITH valid control token, Emergency Stop still blocks apps/launch and phase6/run
            valid_tok = security_gateway.http_control_token
            self.assertEqual(post_raw("/api/automation/apps/launch", {"app": "calc"}, token=valid_tok), 403)
            self.assertEqual(post_raw("/api/phase6/dev/run", {"prompt": "build express api"}, token=valid_tok), 403)

            # Valid control token can reset emergency stop legitimately
            self.assertEqual(post_raw("/api/automation/reset-emergency-stop", {}, token=valid_tok), 200)
            self.assertFalse(security_gateway.is_emergency_stopped())
        finally:
            srv.should_exit = True
            security_gateway.reset_emergency_stop(source="test_08_cleanup")


if __name__ == "__main__":
    unittest.main(verbosity=2)
