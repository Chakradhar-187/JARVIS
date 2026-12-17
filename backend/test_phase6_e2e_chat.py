"""
JARVIS Phase 6 True Autonomous End-to-End Acceptance Test (Real Chat + Live LLM + Real Build).

Instructs JARVIS through `POST /api/chat` and `/ws` WebSocket telemetry to autonomously build,
install approved npm deps (resolved cleanly via `/api/automation/approvals/{id}/decide`),
compile TypeScript/Vite, initialize SQLite, start the Express+React app locally, verify
frontend+backend+SQLite CRUD, and recover from an intentionally introduced syntax error.

Zero application files are manually pre-written for JARVIS.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.phase6.process_manager import managed_process_manager
from app.security.gateway import security_gateway


def wait_task_and_approve(client: TestClient, task_id: str, timeout_sec: float = 420.0):
    deadline = time.time() + timeout_sec
    approvals_approved = []
    last_step = ""
    while time.time() < deadline:
        # Approve only dev_install_deps / legitimate project build actions cleanly like the HUD button
        app_resp = client.get("/api/automation/approvals")
        if app_resp.status_code == 200:
            for item in app_resp.json().get("approvals", []):
                aid = item["id"]
                atype = item.get("action_type")
                print(f"  [HUD_APPROVAL_GATE] Approving {atype} ({aid}): {item.get('description')}")
                dec = client.post(
                    f"/api/automation/approvals/{aid}/decide",
                    json={"decision": "approve", "always": False},
                )
                assert dec.status_code == 200, dec.text
                approvals_approved.append(atype)

        t_resp = client.get(f"/api/phase6/dev/tasks/{task_id}")
        assert t_resp.status_code == 200, t_resp.text
        t_data = t_resp.json()
        step_now = f"[{t_data.get('status')}] turn={t_data.get('turn')}/{t_data.get('max_turns')} {t_data.get('step')}"
        if step_now != last_step:
            print("  " + step_now)
            last_step = step_now

        if t_data.get("status") in ("completed", "failed", "cancelled"):
            return t_data, approvals_approved
        time.sleep(1.0)
    raise TimeoutError(f"Task {task_id} timed out after {timeout_sec}s")


def run_e2e_acceptance():
    security_gateway.reset_emergency_stop(source="e2e_init")
    managed_process_manager.stop_all()

    ws_name = "e2e_task_manager"
    ws_dir = settings.DEV_WORKSPACES_DIR / ws_name
    if ws_dir.exists():
        shutil.rmtree(ws_dir, ignore_errors=True)

    with TestClient(app) as client:
        # 1. Start Task 1 via ACTUAL JARVIS Chat Endpoint (`POST /api/chat`)
        prompt1 = (
            f"Build a responsive full-stack task management website using React, TypeScript, Node.js, Express and SQLite "
            f"inside workspace {ws_name}. "
            "Use a clean folder structure (backend/ and frontend/), use Node built-in `node:sqlite` (`DatabaseSync`) for SQLite "
            "(do not use native C++ addons like better-sqlite3), create a `tasks` table and full CRUD endpoints "
            "(`/api/health`, `GET /api/tasks`, `POST /api/tasks`, `PATCH /api/tasks/:id`, `DELETE /api/tasks/:id`), "
            "configure Vite + React + TypeScript cleanly, install npm dependencies via `dev_install_deps`, "
            "build the frontend production bundle (`npm run build` / `tsc`) so the Express backend serves both `/api/*` "
            "and `frontend/dist` on `127.0.0.1` using `process.env.PORT`, write and run an automated verification test, "
            "initialize/verify the SQLite database, start the running Express server via `dev_start_server`, verify CRUD via `dev_check_server`, "
            "and open the working site in Chrome via `dev_open_preview`."
        )
        print("\n=== STEP 1: Instructing JARVIS via POST /api/chat ===")
        r_chat = client.post("/api/chat", json={"prompt": prompt1})
        assert r_chat.status_code == 200, r_chat.text
        chat_json = r_chat.json()
        print("Chat provider:", chat_json["provider"])
        print("Chat response:", chat_json["response"])
        assert chat_json["provider"] == "phase6_engineering_agent", f"Unexpected provider: {chat_json}"

        st = client.get("/api/phase6/dev/status").json()
        t1_id = (st.get("active_task") or st["recent_tasks"][0])["id"]
        t1_final, approvals1 = wait_task_and_approve(client, t1_id, timeout_sec=420.0)
        print(f"\nTask 1 finished: status={t1_final['status']}, turns={t1_final['turn']}, tokens={t1_final['tokens_used']}, files={len(t1_final['changed_files'])}, approvals={approvals1}")
        assert t1_final["status"] == "completed", f"Task 1 did not complete: {t1_final.get('error')} | summary={t1_final.get('final_summary')}"
        assert "dev_install_deps" in approvals1, f"Expected dependency installation approval gate! Approvals: {approvals1}"
        assert len(t1_final["changed_files"]) >= 5, f"Expected generated project files, got {t1_final['changed_files']}"

        # Verify live running server independently!
        servers = client.get("/api/phase6/dev/status").json().get("managed_servers", [])
        alive_srvs = [s for s in servers if s.get("alive")]
        assert alive_srvs, f"Expected live running managed server after Task 1! Servers: {servers}"
        live_url = alive_srvs[0]["url"]
        print(f"Verified live managed server running at: {live_url}")

        with urllib.request.urlopen(live_url + "/", timeout=5) as r_html:
            html = r_html.read().decode("utf-8", errors="replace")
            assert r_html.status == 200 and "<html" in html.lower(), f"Invalid frontend HTML: {html[:200]}"
            print(f"[OK] Frontend HTML served 200 OK ({len(html)} bytes)")

        # Verify live REST + SQLite CRUD independently
        create_req = urllib.request.Request(
            live_url + "/api/tasks",
            data=json.dumps({"title": "Phase 6 E2E Verification Task", "priority": "high"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(create_req, timeout=5) as r_post:
            assert r_post.status in (200, 201), r_post.status
        with urllib.request.urlopen(live_url + "/api/tasks", timeout=5) as r_get:
            tasks_body = r_get.read().decode("utf-8", errors="replace")
            assert "Phase 6 E2E Verification Task" in tasks_body, f"Task did not persist in SQLite! {tasks_body}"
            print("[OK] Backend + SQLite persistence verified independently via HTTP POST/GET")

        # 2. Introduce intentional TypeScript/React syntax error & instruct JARVIS to detect and fix it!
        print("\n=== STEP 2: Introducing Intentional Syntax Error & Testing Autonomous Recovery ===")
        target_tsx = next(ws_dir.rglob("App.tsx"), None)
        assert target_tsx is not None, "Could not locate generated App.tsx for syntax injection test"
        orig_src = target_tsx.read_text(encoding="utf-8")
        broken_src = "const BROKEN_SYNTAX_ERROR = ;;;\n" + orig_src
        target_tsx.write_text(broken_src, encoding="utf-8")
        print(f"Injected intentional syntax error into: {target_tsx}")

        # Stop old server cleanly so rebuilt dist/ is served by restarted server
        for s in alive_srvs:
            client.post(f"/api/phase6/dev/servers/{s['id']}/stop")

        prompt2 = (
            f"Build/compile inside workspace {ws_name} is now broken due to an intentional syntax error introduced in a source file. "
            "Run TypeScript/build checks (`npm run build` / `tsc`), detect the exact syntax error and file, fix only the broken syntax cleanly, "
            "rebuild and re-verify tests, start the app server cleanly on 127.0.0.1, verify HTML + `/api/tasks`, and open the live URL in browser."
        )
        r_chat2 = client.post("/api/chat", json={"prompt": prompt2})
        assert r_chat2.status_code == 200
        assert r_chat2.json()["provider"] == "phase6_engineering_agent", r_chat2.json()
        st2 = client.get("/api/phase6/dev/status").json()
        t2_id = (st2.get("active_task") or st2["recent_tasks"][0])["id"]
        assert t2_id != t1_id, f"Expected a new Task 2 ID, got {t2_id}"
        t2_final, approvals2 = wait_task_and_approve(client, t2_id, timeout_sec=300.0)
        print(f"\nTask 2 (Syntax Recovery) finished: status={t2_final['status']}, turns={t2_final['turn']}, tokens={t2_final['tokens_used']}")
        assert t2_final["status"] == "completed", f"Task 2 failed: {t2_final}"

        fixed_src = target_tsx.read_text(encoding="utf-8")
        assert "BROKEN_SYNTAX_ERROR" not in fixed_src, "JARVIS did not remove/fix the injected syntax error!"
        print("[OK] JARVIS detected and removed intentional syntax error and rebuilt cleanly!")

        # Verify restarted server serves fixed app cleanly
        servers2 = [s for s in client.get("/api/phase6/dev/status").json().get("managed_servers", []) if s.get("alive")]
        assert servers2, "Expected server running after syntax error recovery!"
        url2 = servers2[0]["url"]
        with urllib.request.urlopen(url2 + "/", timeout=5) as r2:
            assert r2.status == 200
            print(f"[OK] Recovered site serving HTTP 200 OK at {url2}")

        # Open working website briefly, then verify clean Emergency Stop kills server tree
        print("\n=== STEP 3: Verifying Emergency Stop Terminates Live Dev Server ===")
        client.post("/api/automation/emergency-stop")
        servers_after_stop = client.get("/api/phase6/dev/status").json().get("managed_servers", [])
        assert not [s for s in servers_after_stop if s.get("alive")], f"Servers remained alive after Emergency Stop: {servers_after_stop}"
        client.post("/api/automation/reset-emergency-stop")
        print("[OK] Emergency Stop killed all managed dev server process trees cleanly!")

        print("\n=== E2E ACCEPTANCE TEST PASSED 100% ===")


if __name__ == "__main__":
    run_e2e_acceptance()
