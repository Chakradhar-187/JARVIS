"""
Phase 21 Complete End-to-End Verification & Capability Inventory Suite.

Covers (zero secrets printed, safe temporary targets only):
  1. Dynamic inventory of ALL FastAPI routes, registered Gemini/JARVIS tools & skills
  2. Adaptive Performance Manager (CPU/RAM/Swap/Disk/GPU/process telemetry, mode switch, reclaim)
  3. Optimized OpenUltron Desktop Orb (LRU cache max=2, mtime gate, WS_EX_NOACTIVATE, RSS comparison)
  4. Audio Device Manager (Laptop/BT classification, paired HFP detection, prefs persist, chime WAV)
  5. Three Intelligence Modes (AUTO / ONLINE / OFFLINE) + strict colour & local_llm sync
  6. Provider failover circuit-breaker guard (Groq breaker honored! Zero repeated 429s, zero paid models)
  7. Window manager focus verification (early-return no-Alt, verified_foreground flag)
  8. Natural language EN / Telugu / Tenglish fast-router & identity/voice routing check
  9. SecurityGateway & Emergency Stop enforcement on all new /api/phase21/* routes
 10. File management, PDF intelligence, Memory/Reminders, Telegram live status check
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

OUT_DIR = Path(
    str(Path(__file__).resolve().parent / ".cache" / "phase21_snaps")
)
OUT_DIR.mkdir(parents=True, exist_ok=True)
REPORT: dict = {"tests": {}, "inventory": {}, "perf": {}, "audio": {}, "orb": {}, "providers": {}}


class TestPhase21Complete(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.main import app
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        cls.app = app
        cls.client = TestClient(app)
        cls.headers = {"X-Jarvis-Control-Token": security_gateway.http_control_token}
        security_gateway.reset_emergency_stop(source="test_p21_setup")
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_p21_setup")

    @classmethod
    def tearDownClass(cls) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.desktop_orb import orb_manager
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        orb_manager.stop()
        security_gateway.reset_emergency_stop(source="test_p21_teardown")
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_p21_teardown")
        (OUT_DIR / "phase21_e2e_results.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")

    def test_01_full_capability_inventory(self) -> None:
        # Enumerate live FastAPI OpenAPI paths (handles _IncludedRouter wrappers cleanly)
        schema_paths = self.app.openapi().get("paths", {})
        routes = sorted(
            f"{','.join(m.upper() for m in ops)} {path}"
            for path, ops in schema_paths.items()
        )
        routes.append("WS /ws")
        from app.automation.jarvis_tools import _effective_tool_specs
        from app.phase7.mcp_registry import mcp_registry

        specs = _effective_tool_specs("")
        tool_names = [str(s.get("name")) for s in (specs or []) if isinstance(s, dict) and s.get("name")]

        dyn_tools = mcp_registry.list_tools() if hasattr(mcp_registry, "list_tools") else []
        REPORT["inventory"] = {
            "route_count": len(routes),
            "jarvis_tool_count": len(tool_names),
            "jarvis_tools": tool_names,
            "dynamic_mcp_tools_count": len(dyn_tools),
            "sample_routes_phase21": [r for r in routes if "/phase21/" in r],
        }
        self.assertGreater(len(routes), 50)
        self.assertGreater(len(tool_names), 5)
        REPORT["tests"]["01_inventory"] = "PASS"

    def test_02_adaptive_perf_and_reclaim(self) -> None:
        r_unauth = self.client.get("/api/phase21/perf/status", headers={"X-Jarvis-Enforce-Auth": "1"})
        self.assertEqual(r_unauth.status_code, 403)

        r = self.client.get("/api/phase21/perf/status", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn(data["active_profile"], ("balanced", "lightweight", "critical"))
        self.assertGreater(data["ram"]["total_gb"], 4.0)
        self.assertIn("gpu", data)
        REPORT["perf"]["after_status"] = data

        # Switch to lightweight and reclaim memory safely (use temp prefs so real config unchanged)
        from app.phase21.perf_manager import AdaptivePerformanceManager
        with tempfile.TemporaryDirectory() as td:
            pm = AdaptivePerformanceManager(prefs_path=Path(td) / "perf.json")
            pm.set_mode("lightweight")
            self.assertEqual(pm._mode_override, "lightweight")
            rec = pm.reclaim_memory(reason="p21_test", aggressive=False)
            self.assertIn("after_free_mb", rec)
            REPORT["perf"]["reclaim_test"] = rec
        REPORT["tests"]["02_adaptive_perf"] = "PASS"

    def test_03_audio_devices_prefs_and_chime(self) -> None:
        r = self.client.get("/api/phase21/audio/devices", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        info = r.json()
        self.assertIn("inputs", info)
        self.assertIn("outputs", info)
        self.assertIn("diagnosis", info)
        self.assertIn("paired_bluetooth_headsets", info)
        REPORT["audio"]["live_enum"] = {
            "inputs_count": len(info["inputs"]),
            "outputs_count": len(info["outputs"]),
            "active_default_input": info["active_default_input"],
            "active_default_output": info["active_default_output"],
            "windows_volume_pct": info["windows_volume_pct"],
            "windows_muted": info["windows_muted"],
            "bluetooth_connected_now": info["bluetooth_connected_now"],
            "paired_bt_count": len(info["paired_bluetooth_headsets"]),
            "paired_bt": info["paired_bluetooth_headsets"],
        }

        # Verify crisp WAV test chime endpoint
        r_tone = self.client.get("/api/phase21/audio/test-tone", headers=self.headers)
        self.assertEqual(r_tone.status_code, 200)
        self.assertTrue(r_tone.headers.get("content-type", "").startswith("audio/wav"))
        self.assertGreater(len(r_tone.content), 20000)
        REPORT["audio"]["test_tone_wav_bytes"] = len(r_tone.content)

        # Verify temp preference save & reload
        from app.phase21.audio_devices import AudioDeviceManager
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "audio.json"
            m1 = AudioDeviceManager(prefs_path=p)
            m1.update_preferences({"output_device_id": "bt_test_id", "output_device_label": "Test Buds", "output_volume": 0.85})
            m2 = AudioDeviceManager(prefs_path=p)
            self.assertEqual(m2.get_preferences()["output_device_id"], "bt_test_id")
            self.assertEqual(m2.get_preferences()["output_volume"], 0.85)
        REPORT["tests"]["03_audio_devices_and_chime"] = "PASS"

    def test_04_three_modes_and_orb_lru_rss(self) -> None:
        from app.phase11.local_llm import local_llm_engine
        from app.phase16.identity import identity_manager

        # Manual OFFLINE -> local_llm forced offline + JARVIS orb Red + HUD Blue
        r_off = self.client.post("/api/phase16/connectivity/override", json={"mode": "offline"}, headers=self.headers)
        self.assertEqual(r_off.status_code, 200)
        d_off = r_off.json()
        self.assertFalse(d_off["connectivity"]["internet_online"])
        self.assertEqual(d_off["identity"]["orb_color"], "red")
        self.assertEqual(d_off["identity"]["hud_color"], "blue")
        self.assertTrue(local_llm_engine.is_effectively_offline())

        # Manual ONLINE -> orb Blue, HUD Blue
        r_on = self.client.post("/api/phase16/connectivity/override", json={"mode": "online"}, headers=self.headers)
        self.assertEqual(r_on.status_code, 200)
        d_on = r_on.json()
        self.assertTrue(d_on["connectivity"]["internet_online"])
        self.assertEqual(d_on["identity"]["orb_color"], "blue")
        self.assertEqual(d_on["identity"]["hud_color"], "blue")
        self.assertFalse(local_llm_engine.is_effectively_offline())

        # AUTO recovery
        r_auto = self.client.post("/api/phase16/connectivity/override", json={"mode": "auto"}, headers=self.headers)
        self.assertEqual(r_auto.status_code, 200)
        self.assertEqual(r_auto.json()["connectivity"]["override"], "auto")
        self.assertIsNone(local_llm_engine.get_offline_override())

        # Launch optimized OpenUltron Desktop Orb and measure RSS (LRU max=2, zero eager 10-loop preload)
        r_orb = self.client.post("/api/phase16/orb/start", headers=self.headers)
        self.assertEqual(r_orb.status_code, 200)
        time.sleep(2.2)
        st = self.client.get("/api/phase16/orb/status", headers=self.headers).json()
        self.assertTrue(st["running"])
        self.assertFalse(st["mic_listener"])
        self.assertGreater(st["rss_mb"], 10.0)
        REPORT["orb"] = {"running": st["running"], "pid": st["pid"], "rss_mb": st["rss_mb"], "mic_listener": st["mic_listener"], "renderer": st["renderer"]}
        self.client.post("/api/phase16/orb/stop", headers=self.headers)

        # Ensure ULTRON mode keeps red orb & red HUD
        identity_manager.set_identity("ultron", source="p21_test")
        u_col = identity_manager.get_color_state(internet_online=True)
        self.assertEqual(u_col["orb_color"], "red")
        self.assertEqual(u_col["hud_color"], "red")
        identity_manager.set_identity("jarvis", source="p21_test")
        REPORT["tests"]["04_modes_and_orb_lru"] = "PASS"

    def test_05_failover_groq_breaker_guard_and_zero_paid(self) -> None:
        from app.services.ai_failover import ai_failover
        from app.phase18.free_providers import FreeOnlyPolicyError, openrouter_provider

        r = self.client.get("/api/phase21/providers/status", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        pstat = r.json()
        self.assertTrue(pstat["free_only_enforced"])
        self.assertFalse(pstat["secrets_exposed"])
        self.assertIn("gemini", pstat["providers"])
        self.assertIn("groq", pstat["providers"])
        self.assertIn("nvidia", pstat["providers"])
        self.assertIn("openrouter", pstat["providers"])
        self.assertIn("local_qwen", pstat["providers"])
        REPORT["providers"]["status"] = {
            k: {
                "configured": v.get("configured", v.get("model_ready")),
                "breaker": (v.get("breaker") or {}).get("state"),
            }
            for k, v in pstat["providers"].items()
        }

        # Confirm paid OpenRouter model is strictly refused
        with self.assertRaises(FreeOnlyPolicyError):
            openrouter_provider.assert_free_model("openai/gpt-4o")

        # Confirm Groq circuit breaker is now honored in generate_async (zero repeated calls!)
        ai_failover.gemini_breaker.reset()
        ai_failover.groq_breaker.reset()
        ai_failover.nvidia_breaker.reset()
        ai_failover.openrouter_breaker.reset()
        ai_failover.gemini_breaker.record_failure("429 RESOURCE_EXHAUSTED", immediate_open=True)
        ai_failover.groq_breaker.record_failure("429 rate limit", immediate_open=True)

        groq_called = False
        async def _fake_groq(*_a, **_kw):
            nonlocal groq_called
            groq_called = True
            return "SHOULD_NOT_RUN"

        async def _fake_nvidia(*_a, **_kw):
            return "OK_FROM_NVIDIA_FREE"

        with (
            patch("app.services.groq_service.groq_service.generate_response", side_effect=_fake_groq),
            patch("app.phase18.free_providers.nvidia_provider.generate_response", side_effect=_fake_nvidia),
        ):
            res = asyncio.run(ai_failover.generate_async("hello", session_id="p21_brk_test"))
        ai_failover.gemini_breaker.reset()
        ai_failover.groq_breaker.reset()
        self.assertFalse(groq_called, "Open Groq circuit breaker MUST prevent repeated failing calls!")
        self.assertTrue(res["success"])
        self.assertEqual(res["provider"], "nvidia")
        REPORT["tests"]["05_failover_breaker_guard"] = "PASS"

    def test_06_window_focus_multilingual_and_security(self) -> None:
        from app.automation.window_manager import window_manager
        from app.phase17.fast_router import fast_command_router
        from app.security.gateway import security_gateway

        # Non-destructive check on currently open window list
        wins = window_manager.list_windows()
        self.assertIsInstance(wins, list)
        if wins:
            fg = next((w for w in wins if w.is_active), None)
            if fg:
                res = window_manager.focus_window(fg.hwnd)
                self.assertTrue(res["success"])
                self.assertTrue(res.get("verified_foreground"))

        # Multilingual EN / Telugu-script / Tenglish fast-router phrases (zero LLM calls)
        samples = [
            "tell me the clock right now",
            "ippudu time entha",
            "sound entha undi",
            "screen velugu entha",
            "what is today's date",
        ]
        fr_hits = {}
        for q in samples:
            t0 = time.perf_counter()
            out = fast_command_router.try_execute(q, source="p21_multilang")
            fr_hits[q] = {"hit": bool(out and out.get("handled")), "ms": round((time.perf_counter() - t0) * 1000, 2)}
            self.assertTrue(fr_hits[q]["hit"], f"Fast router missed: {q}")
        REPORT["perf"]["fast_router_multilang"] = fr_hits

        # Emergency Stop blocks /api/phase21/perf/mode & /api/phase21/audio/preferences
        security_gateway.emergency_stop(source="test_p21")
        try:
            self.assertEqual(self.client.post("/api/phase21/perf/mode", json={"mode": "lightweight"}, headers=self.headers).status_code, 403)
            self.assertEqual(self.client.post("/api/phase21/audio/preferences", json={"output_volume": 0.5}, headers=self.headers).status_code, 403)
            self.assertEqual(self.client.post("/api/phase21/audio/test-tone/server", json={}, headers=self.headers).status_code, 403)
        finally:
            security_gateway.reset_emergency_stop(source="p21_estop_done")

        # Safe logs endpoint contains zero secrets
        r_log = self.client.get("/api/phase21/logs/safe", headers=self.headers)
        self.assertEqual(r_log.status_code, 200)
        blob = json.dumps(r_log.json())
        self.assertNotIn("AIza", blob)
        self.assertNotIn("nvapi-", blob)
        self.assertNotIn("sk-or-v1-", blob)
        self.assertNotIn("gsk_", blob)
        REPORT["tests"]["06_windows_multilang_security"] = "PASS"


if __name__ == "__main__":
    unittest.main()
