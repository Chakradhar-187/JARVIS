"""
Phase 18 Comprehensive Verification Suite (NVIDIA Nemotron & OpenRouter Free-Only Integration).

Explicitly distinguishes LIVE verified results from SIMULATED tests (no secret keys leaked).
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

OUT_DIR = Path(
    str(Path(__file__).resolve().parent / ".cache" / "phase18_snaps")
)
OUT_DIR.mkdir(parents=True, exist_ok=True)
RESULTS = {"live": {}, "simulated": {}}


class TestPhase18Complete(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.main import app
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        cls.app = app
        cls.client = TestClient(app)
        cls.headers = {"X-Jarvis-Control-Token": security_gateway.http_control_token}
        security_gateway.reset_emergency_stop(source="test_p18_setup")
        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_p18_setup")

    @classmethod
    def tearDownClass(cls) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        security_gateway.reset_emergency_stop(source="test_p18_teardown")
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_p18_teardown")
        (OUT_DIR / "phase18_results.json").write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")

    def test_01_live_openrouter_free_catalog_and_health(self) -> None:
        from app.phase18.free_providers import openrouter_provider

        live_cat = openrouter_provider.refresh_free_catalog(force=True)
        self.assertGreater(len(live_cat), 0, "Expected live $0.00 :free models from OpenRouter public catalog")
        for mid, meta in live_cat.items():
            self.assertTrue(mid.endswith(":free"), f"Non-free model leaked into catalog: {mid}")
            self.assertEqual(str(meta.get("prompt_price")), "0")
            self.assertEqual(str(meta.get("completion_price")), "0")

        r_stat = self.client.get("/api/phase18/status", headers=self.headers)
        self.assertEqual(r_stat.status_code, 200)
        body = r_stat.json()
        self.assertTrue(body["free_only_policy"])
        self.assertFalse(body["paid_fallback_allowed"])
        self.assertFalse(body["telegram_implemented"])
        raw_txt = json.dumps(body)
        self.assertNotIn("nvapi-", raw_txt)
        self.assertNotIn("sk-or-v1-", raw_txt)

        r_health = self.client.get("/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.json()["services"]["free_only_policy"])

        RESULTS["live"]["openrouter_public_free_catalog_count"] = len(live_cat)
        RESULTS["live"]["openrouter_sample_models"] = list(live_cat.keys())[:6]
        RESULTS["live"]["nvidia_key_configured"] = body["providers"]["nvidia"]["configured"]
        RESULTS["live"]["openrouter_key_configured"] = body["providers"]["openrouter"]["configured"]
        RESULTS["live"]["telegram_implemented"] = body["telegram_implemented"]

    def test_02_strict_free_only_billing_firewall(self) -> None:
        from app.phase18.free_providers import (
            FreeOnlyPolicyError,
            configure_free_keys,
            nvidia_provider,
            openrouter_provider,
        )

        # OpenRouter must block non-:free and unknown paid models
        for bad in ("openai/gpt-4o", "anthropic/claude-sonnet-4", "nvidia/nemotron-3-ultra-550b-a55b", "evil/fake-paid:free"):
            with self.assertRaises(FreeOnlyPolicyError):
                openrouter_provider.assert_free_model(bad)

        # NVIDIA must block non-allowlisted models and rogue proxy endpoints
        with self.assertRaises(FreeOnlyPolicyError):
            nvidia_provider.assert_free_model("meta/llama-paid-999b")

        with patch("app.phase18.free_providers.settings.NVIDIA_API_BASE", "https://evil-paid-proxy.example.com/v1"):
            with self.assertRaises(FreeOnlyPolicyError):
                _ = nvidia_provider.base_url

        # Key config must reject paid model overrides
        with tempfile.TemporaryDirectory() as td:
            env_f = Path(td) / ".env"
            env_f.write_text("GEMINI_API_KEY=keep_me\n", encoding="utf-8")
            with self.assertRaises(FreeOnlyPolicyError):
                configure_free_keys(openrouter_model="openai/gpt-4o", env_path=env_f)
            with self.assertRaises(FreeOnlyPolicyError):
                configure_free_keys(nvidia_model="openai/gpt-5", env_path=env_f)

        # OpenRouter HTTP 402 payment required must immediately raise FreeOnlyPolicyError
        fake_resp = type("R", (), {"status_code": 402, "json": lambda self: {}})()
        with patch.object(type(openrouter_provider), "api_key", new_callable=lambda: property(lambda s: "sk-or-v1-testdummykey1234567890")):
            with patch("httpx.Client.post", return_value=fake_resp):
                with self.assertRaises(FreeOnlyPolicyError):
                    openrouter_provider.generate_sync("hi", model="nvidia/nemotron-3-ultra-550b-a55b:free")

        RESULTS["simulated"]["billing_firewall_blocks_paid_models"] = True
        RESULTS["simulated"]["http_402_blocked_no_charge"] = True

    def test_03_credential_redaction_and_secure_key_writer(self) -> None:
        from app.phase18.free_providers import configure_free_keys
        from app.security.gateway import security_gateway
        from app.security.redaction import strip_credentials

        sample = "leak nvapi-AbCdEf12345678901234567890 and sk-or-v1-ZyXwVu98765432109876543210 NVIDIA_API_KEY=abc123456789"
        red = strip_credentials(sample)
        self.assertNotIn("nvapi-AbCdEf", red)
        self.assertNotIn("sk-or-v1-ZyXwVu", red)
        self.assertNotIn("abc123456789", red)

        # Auth enforcement & Emergency Stop on /api/phase18/keys
        self.assertEqual(
            self.client.post("/api/phase18/keys", headers={"X-Jarvis-Enforce-Auth": "1"}, json={"nvidia_api_key": "nvapi-x"}).status_code,
            403,
        )
        security_gateway.emergency_stop(source="test_p18_estop")
        try:
            self.assertEqual(
                self.client.post("/api/phase18/keys", headers=self.headers, json={"nvidia_api_key": "nvapi-x"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.delete("/api/phase18/keys/nvidia", headers=self.headers).status_code,
                403,
            )
        finally:
            security_gateway.reset_emergency_stop(source="test_p18_estop_clear")

        # Isolated temp .env atomic write preserves existing keys & never echoes values
        with tempfile.TemporaryDirectory() as td:
            env_f = Path(td) / ".env"
            env_f.write_text("EXISTING_KEY=preserve_123\n", encoding="utf-8")
            fake_nv = "nvapi-TESTONLYDONOTSAVE000000000000"
            with patch.dict(os.environ, {}, clear=False):
                # Backup real settings values
                from app.config import settings

                orig_nv, orig_or = settings.NVIDIA_API_KEY, settings.OPENROUTER_API_KEY
                try:
                    out = configure_free_keys(nvidia_api_key=fake_nv, env_path=env_f)
                    self.assertTrue(out["nvidia_configured"])
                    self.assertNotIn(fake_nv, json.dumps(out))
                    txt = env_f.read_text(encoding="utf-8")
                    self.assertIn("EXISTING_KEY=preserve_123", txt)
                    self.assertIn(f"NVIDIA_API_KEY={fake_nv}", txt)
                finally:
                    settings.NVIDIA_API_KEY, settings.OPENROUTER_API_KEY = orig_nv, orig_or
                    os.environ.pop("NVIDIA_API_KEY", None)

        RESULTS["simulated"]["redaction_nvapi_and_openrouter"] = True
        RESULTS["simulated"]["secure_env_writer_zero_echo"] = True
        RESULTS["simulated"]["auth_403_and_estop_verified"] = True

    def test_04_five_provider_intelligent_routing_matrix(self) -> None:
        from app.phase10.router import model_router

        # Simulate ALL 5 providers available simultaneously
        fake_avail = {
            "gemini_ready": True,
            "groq_ready": True,
            "nvidia_ready": True,
            "openrouter_ready": True,
            "local_llama_ready": True,
            "ollama_ready": False,
            "ollama_models": [],
            "free_ram_gb": 2.5,
            "degraded_models": {},
            "offline_mode": False,
        }
        with patch.object(model_router, "_live_availability", return_value=fake_avail):
            # 1. Complex coding + tool requirement -> top strong tool-capable provider
            d_code = model_router.route_query(
                "Architect and implement a full-stack React TypeScript FastAPI SQLite application step by step",
                require_tools=True,
            )
            self.assertIn(d_code.selected_provider, ("nvidia", "openrouter", "gemini", "groq"))
            # 2. Vision query -> ONLY vision-capable models allowed
            d_vis = model_router.route_query("Describe what is shown in this camera image", has_image=True)
            self.assertIn(d_vis.selected_provider, ("gemini", "nvidia", "openrouter"))
            if d_vis.selected_provider in ("nvidia", "openrouter"):
                self.assertIn("vl", d_vis.selected_model.lower())
            # 3. Explicit provider preferences work cleanly
            d_nv = model_router.route_query("Explain quicksort algorithm", preferred_provider="nvidia")
            self.assertEqual(d_nv.selected_provider, "nvidia")
            d_or = model_router.route_query("Explain mergesort algorithm", preferred_provider="openrouter")
            self.assertEqual(d_or.selected_provider, "openrouter")
            self.assertTrue(d_or.selected_model.endswith(":free"))

        # Check all 5 providers appear across routing choices
        RESULTS["simulated"]["route_complex_coding"] = f"{d_code.selected_provider}:{d_code.selected_model}"
        RESULTS["simulated"]["route_vision"] = f"{d_vis.selected_provider}:{d_vis.selected_model}"
        RESULTS["simulated"]["route_nvidia_pref"] = f"{d_nv.selected_provider}:{d_nv.selected_model}"
        RESULTS["simulated"]["route_openrouter_pref"] = f"{d_or.selected_provider}:{d_or.selected_model}"

    def test_05_failover_chain_and_orb_colour_stability(self) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.phase18.free_providers import nvidia_provider, openrouter_provider
        from app.services.ai_failover import ai_failover
        from app.services.gemini_service import gemini_service
        from app.services.groq_service import groq_service

        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_p18_fo")

        # 1. Gemini & Groq fail (429/timeout) -> NVIDIA Nemotron catches turn; orb STAYS BLUE!
        async def _fail_gem(*a, **kw):
            raise RuntimeError("HTTP 429 quota exhausted")

        async def _fail_groq(*a, **kw):
            raise RuntimeError("HTTP 429 rate limit")

        async def _ok_nv(*a, **kw):
            nvidia_provider.last_usage = {"model": "nvidia/nemotron-3-ultra-550b-a55b", "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            return "Hello from simulated NVIDIA Nemotron free endpoint."

        async def _ok_or(*a, **kw):
            openrouter_provider.last_usage = {"model": "nvidia/nemotron-3-ultra-550b-a55b:free", "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            return "Hello from simulated OpenRouter :free endpoint."

        with patch.object(gemini_service, "generate_response", side_effect=_fail_gem), \
             patch.object(groq_service, "generate_response", side_effect=_fail_groq), \
             patch.object(type(nvidia_provider), "is_available", new_callable=lambda: property(lambda s: True)), \
             patch.object(nvidia_provider, "generate_response", side_effect=_ok_nv):
            res_nv = asyncio.run(ai_failover.generate_async("Say hello", session_id="test_p18_nv"))
            self.assertTrue(res_nv["success"])
            self.assertEqual(res_nv["provider"], "nvidia")
            self.assertTrue(res_nv["failed_over"])
            self.assertTrue(res_nv["free_verified"])
            # Connectivity & JARVIS Blue orb MUST NOT flip red on HTTP 429 quota failures!
            self.assertTrue(connectivity_monitor.is_online())
            self.assertEqual(identity_manager.get_color_state()["orb_color"], "blue")

        # 2. Gemini + Groq + NVIDIA fail -> OpenRouter :free catches turn; orb STILL BLUE!
        with patch.object(gemini_service, "generate_response", side_effect=_fail_gem), \
             patch.object(groq_service, "generate_response", side_effect=_fail_groq), \
             patch.object(type(nvidia_provider), "is_available", new_callable=lambda: property(lambda s: True)), \
             patch.object(nvidia_provider, "generate_response", side_effect=_fail_groq), \
             patch.object(type(openrouter_provider), "is_available", new_callable=lambda: property(lambda s: True)), \
             patch.object(openrouter_provider, "generate_response", side_effect=_ok_or):
            res_or = asyncio.run(ai_failover.generate_async("Say hello", session_id="test_p18_or"))
            self.assertTrue(res_or["success"])
            self.assertEqual(res_or["provider"], "openrouter")
            self.assertTrue(res_or["free_verified"])
            self.assertEqual(identity_manager.get_color_state()["orb_color"], "blue")

        # Reset breakers cleanly after simulated 429s
        ai_failover.gemini_breaker.reset()
        ai_failover.groq_breaker.reset()
        ai_failover.nvidia_breaker.reset()
        ai_failover.openrouter_breaker.reset()

        RESULTS["simulated"]["failover_gemini_groq_to_nvidia"] = True
        RESULTS["simulated"]["failover_to_openrouter_free"] = True
        RESULTS["simulated"]["orb_stayed_blue_during_429"] = True

    def test_06_complete_offline_isolation(self) -> None:
        from app.phase10.router import model_router
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.phase18.free_providers import nvidia_provider, openrouter_provider

        connectivity_monitor.set_override("offline")
        try:
            # Even if keys were present, offline mode MUST refuse cloud calls immediately
            with patch.object(type(nvidia_provider), "api_key", new_callable=lambda: property(lambda s: "nvapi-fake12345678901234567890")):
                with self.assertRaisesRegex(RuntimeError, "Offline mode active"):
                    nvidia_provider.generate_sync("hi")
            with patch.object(type(openrouter_provider), "api_key", new_callable=lambda: property(lambda s: "sk-or-v1-fake12345678901234567890")):
                with self.assertRaisesRegex(RuntimeError, "Offline mode active"):
                    openrouter_provider.generate_sync("hi")

            dec = model_router.route_query("Help me understand binary search")
            self.assertIn(dec.selected_provider, ("local_llama", "offline_local"))
            self.assertEqual(identity_manager.get_color_state()["orb_color"], "red")
            self.assertEqual(identity_manager.get_color_state()["hud_color"], "blue")
        finally:
            connectivity_monitor.set_override("online")

        # Recovery restores online status & blue orb
        self.assertEqual(identity_manager.get_color_state()["orb_color"], "blue")
        RESULTS["simulated"]["offline_refuses_cloud_nvidia_openrouter"] = True
        RESULTS["simulated"]["offline_routes_to_local_qwen"] = dec.selected_provider

    def test_07_live_fast_command_and_existing_pipeline(self) -> None:
        r = self.client.post("/api/chat", headers=self.headers, json={"prompt": "ippudu time entha", "history": []})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["provider"], "phase17_fast_router")
        RESULTS["live"]["fast_router_tenglish_time"] = r.json()["provider"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
