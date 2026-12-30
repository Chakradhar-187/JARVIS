"""
Phase 16 Comprehensive Verification Suite.

Tests:
  1. Exact 4-row colour matrix (JARVIS/ULTRON x Online/Offline -> Orb/HUD)
  2. Dual identity switching (UI API + natural EN/Telugu/Tenglish voice commands),
     question guard, and restart persistence via disk reload
  3. Strict wake-word isolation (Hey Jarvis ignored in Ultron; Hey Ultron ignored in Jarvis)
  4. Real Voice Routing Matrix & live audio synthesis (no mocks for SAPI5 / Edge+FX / Fish):
     - JARVIS online intro     -> SAPI5 Microsoft David Desktop (male)
     - JARVIS online response  -> Fish Audio Sarah (female, configured FISH_VOICE_ID)
     - JARVIS offline intro/resp -> SAPI5 Microsoft David Desktop (male)
     - ULTRON online           -> Edge TTS en-US-ChristopherNeural (male) + metallic FX DSP
     - ULTRON online Telugu    -> Edge TTS te-IN-MohanNeural (male Telugu) + metallic FX DSP
     - ULTRON offline          -> SAPI5 Microsoft David Desktop + metallic FX DSP
  5. Deduplication guard (identical consecutive TTS call returns deduped=True)
  6. Quota-429 / open LLM circuit breaker does NOT trigger offline mode, voice flip, or red orb
  7. Sudden internet disconnect & reconnect (hysteresis + recovery + never switches identity to ULTRON)
     + offline local pipeline check in both identities
  8. Real PyQt6 floating desktop orb subprocess launch, RAM RSS measurement, zero-mic invariant,
     clean shutdown, and 4 real widget.grab() PNG snapshots
  9. Security & Emergency Stop enforcement on /api/phase16/* routes + shared backend context
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent
SNAP_DIR = Path(
    str(Path(__file__).resolve().parent / ".cache" / "phase16_snaps")
)
SNAP_DIR.mkdir(parents=True, exist_ok=True)


class TestPhase16Complete(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.main import app
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        cls.app = app
        cls.client = TestClient(app)
        cls.headers = {"X-Jarvis-Control-Token": security_gateway.http_control_token}
        cls.saved_identity = identity_manager.get_identity()
        cls.saved_override = connectivity_monitor.get_status().get("override", "auto")
        security_gateway.reset_emergency_stop(source="test_phase16")
        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_setup")

    @classmethod
    def tearDownClass(cls) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.desktop_orb import orb_manager
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        orb_manager.stop()
        security_gateway.reset_emergency_stop(source="test_phase16_teardown")
        connectivity_monitor.set_probe_fn(None)
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_teardown")

    def test_01_exact_colour_matrix(self) -> None:
        from app.phase16.identity import compute_color_matrix

        cases = [
            ("jarvis", True, "blue", "blue"),
            ("jarvis", False, "red", "blue"),
            ("ultron", True, "red", "red"),
            ("ultron", False, "red", "red"),
        ]
        for ident, online, exp_orb, exp_hud in cases:
            res = compute_color_matrix(ident, online)
            self.assertEqual(res["orb_color"], exp_orb, f"{ident}/{online} orb")
            self.assertEqual(res["hud_color"], exp_hud, f"{ident}/{online} hud")

    def test_02_identity_switching_voice_and_persistence(self) -> None:
        from app.phase16.identity import IdentityManager, identity_manager

        # Natural EN / Telugu / Tenglish commands
        self.assertEqual(identity_manager.detect_identity_switch("Switch to Ultron"), "ultron")
        self.assertEqual(identity_manager.detect_identity_switch("Ultron ki switch avvu"), "ultron")
        self.assertEqual(identity_manager.detect_identity_switch("అల్ట్రాన్ మోడ్ ఆన్"), "ultron")
        self.assertEqual(identity_manager.detect_identity_switch("Bring back Jarvis"), "jarvis")
        self.assertEqual(identity_manager.detect_identity_switch("Switch back to Jarvis"), "jarvis")
        self.assertEqual(identity_manager.detect_identity_switch("Jarvis ki maru"), "jarvis")
        self.assertEqual(identity_manager.detect_identity_switch("జార్విస్ కి మారు"), "jarvis")
        # Questions must NOT trigger switches
        self.assertIsNone(identity_manager.detect_identity_switch("What is the difference between Jarvis and Ultron?"))
        self.assertIsNone(identity_manager.detect_identity_switch("Who is Ultron?"))

        # API switching + persistence across restart simulation
        r = self.client.post("/api/phase16/identity", headers=self.headers, json={"identity": "ultron", "source": "test_ui"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["identity"], "ultron")
        self.assertEqual(r.json()["hud_color"], "red")
        self.assertEqual(r.json()["orb_color"], "red")

        reloaded = IdentityManager()
        self.assertEqual(reloaded.get_identity(), "ultron", "Identity did not persist across restart simulation!")

        # Natural voice switch through unified REST chat pipeline
        r_chat = self.client.post(
            "/api/chat",
            headers=self.headers,
            json={"prompt": "Switch back to Jarvis", "history": []},
        )
        self.assertEqual(r_chat.status_code, 200)
        self.assertEqual(r_chat.json()["provider"], "phase16_identity")
        self.assertEqual(identity_manager.get_identity(), "jarvis")

        # Shared backend prompt adapts dynamically without backend duplication
        jp = identity_manager.get_system_prompt(offline=False, identity="jarvis")
        up = identity_manager.get_system_prompt(offline=False, identity="ultron")
        self.assertIn("J.A.R.V.I.S.", jp)
        self.assertIn("U.L.T.R.O.N.", up)
        self.assertIn("TRUTHFULNESS RULE", up)

    def test_03_wake_word_isolation(self) -> None:
        from app.phase16.identity import identity_manager

        identity_manager.set_identity("jarvis", source="test_wake")
        self.assertTrue(identity_manager.matches_wake_word("Hey Jarvis open Notepad"))
        self.assertFalse(identity_manager.matches_wake_word("Hey Ultron open Notepad"))

        identity_manager.set_identity("ultron", source="test_wake")
        self.assertTrue(identity_manager.matches_wake_word("Hey Ultron open Notepad"))
        self.assertFalse(identity_manager.matches_wake_word("Hey Jarvis open Notepad"))

        identity_manager.set_identity("jarvis", source="test_wake_restore")

    def test_04_voice_matrix_real_synthesis_and_dedup(self) -> None:
        from app.phase16.voice_engine import dual_voice_engine

        async def _run():
            # 1. JARVIS online intro -> SAPI5 male David
            r1 = await dual_voice_engine.synthesize(
                "At your service, sir. Phase 16 systems online.",
                identity="jarvis", purpose="intro", online=True, force_fresh=True,
            )
            # 2. JARVIS online response -> Fish Audio Sarah (female)
            r2 = await dual_voice_engine.synthesize(
                "Systems verified and ready, sir.",
                identity="jarvis", purpose="response", online=True, force_fresh=True,
            )
            # 3. Dedup check (identical immediate request)
            r2_dup = await dual_voice_engine.synthesize(
                "Systems verified and ready, sir.",
                identity="jarvis", purpose="response", online=True, force_fresh=False,
            )
            # 4. JARVIS offline intro & response -> SAPI5 male David
            r3 = await dual_voice_engine.synthesize(
                "Offline intelligence ready, sir.",
                identity="jarvis", purpose="response", online=False, force_fresh=True,
            )
            # 5. ULTRON online English -> Edge ChristopherNeural + FX
            r4 = await dual_voice_engine.synthesize(
                "Ultron online. State your objective.",
                identity="ultron", purpose="response", online=True, force_fresh=True,
            )
            # 6. ULTRON online Telugu -> Edge te-IN-MohanNeural + FX
            r5 = await dual_voice_engine.synthesize(
                "అల్ట్రాన్ సిద్ధంగా ఉంది.",
                identity="ultron", purpose="response", online=True, force_fresh=True,
            )
            # 7. ULTRON offline -> SAPI5 David + FX
            r6 = await dual_voice_engine.synthesize(
                "Ultron operating in isolated local mode.",
                identity="ultron", purpose="response", online=False, force_fresh=True,
            )
            return r1, r2, r2_dup, r3, r4, r5, r6

        r1, r2, r2_dup, r3, r4, r5, r6 = asyncio.run(_run())

        self.assertEqual(r1.provider, "sapi5_jarvis_intro_male")
        self.assertEqual(r1.gender, "male")
        self.assertGreater(len(r1.audio_bytes), 5000)

        self.assertIn(r2.provider, ("fish_audio_jarvis_female", "sapi5_jarvis_online_female_fallback"))
        self.assertEqual(r2.gender, "female")
        self.assertGreater(len(r2.audio_bytes), 4000)

        self.assertTrue(r2_dup.deduped)
        self.assertEqual(r2_dup.provider, r2.provider)

        self.assertEqual(r3.provider, "sapi5_jarvis_offline_male")
        self.assertEqual(r3.gender, "male")
        self.assertGreater(len(r3.audio_bytes), 5000)

        self.assertEqual(r4.provider, "edge_ultron_male_fx")
        self.assertEqual(r4.voice, "en-US-ChristopherNeural")
        self.assertTrue(r4.fx_applied)
        self.assertGreater(len(r4.audio_bytes), 10000)

        self.assertEqual(r5.provider, "edge_ultron_male_fx")
        self.assertEqual(r5.voice, "te-IN-MohanNeural")
        self.assertTrue(r5.fx_applied)
        self.assertGreater(len(r5.audio_bytes), 8000)

        self.assertEqual(r6.provider, "sapi5_ultron_offline_fx")
        self.assertTrue(r6.fx_applied)
        self.assertEqual(r6.gender, "male")
        self.assertGreater(len(r6.audio_bytes), 10000)

        # Save metadata summary for PDF report
        summary = {
            "jarvis_online_intro": {"provider": r1.provider, "voice": r1.voice, "gender": r1.gender, "bytes": len(r1.audio_bytes), "ms": r1.latency_ms},
            "jarvis_online_response": {"provider": r2.provider, "voice": r2.voice, "gender": r2.gender, "bytes": len(r2.audio_bytes), "ms": r2.latency_ms},
            "jarvis_dedup": {"deduped": r2_dup.deduped},
            "jarvis_offline_response": {"provider": r3.provider, "voice": r3.voice, "gender": r3.gender, "bytes": len(r3.audio_bytes), "ms": r3.latency_ms},
            "ultron_online_en": {"provider": r4.provider, "voice": r4.voice, "gender": r4.gender, "fx": r4.fx_applied, "bytes": len(r4.audio_bytes), "ms": r4.latency_ms},
            "ultron_online_te": {"provider": r5.provider, "voice": r5.voice, "gender": r5.gender, "fx": r5.fx_applied, "bytes": len(r5.audio_bytes), "ms": r5.latency_ms},
            "ultron_offline_fx": {"provider": r6.provider, "voice": r6.voice, "gender": r6.gender, "fx": r6.fx_applied, "bytes": len(r6.audio_bytes), "ms": r6.latency_ms},
        }
        (SNAP_DIR / "voice_results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print("VOICE_MATRIX_LIVE:", json.dumps(summary))

    def test_05_quota_429_does_not_flip_offline_or_voice(self) -> None:
        from app.phase11.local_llm import local_llm_engine
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.phase16.voice_engine import dual_voice_engine
        from app.services.ai_failover import ai_failover

        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_quota")

        # Force BOTH Gemini & Groq circuit breakers open (simulating HTTP 429 quota exhaustion)
        orig_gem_allow = ai_failover.gemini_breaker.allow_request
        orig_groq_allow = ai_failover.groq_breaker.allow_request
        try:
            ai_failover.gemini_breaker.allow_request = lambda: False
            ai_failover.groq_breaker.allow_request = lambda: False

            conn = connectivity_monitor.get_status()
            self.assertTrue(conn["internet_online"], "HTTP 429 / breaker open MUST NOT flip internet_online False!")
            self.assertTrue(conn["ai_providers_degraded"])
            self.assertTrue(conn["all_cloud_llm_breakers_open"])
            self.assertFalse(local_llm_engine.is_effectively_offline(), "Quota exhaustion MUST NOT trigger offline mode!")

            route = dual_voice_engine.select_route(identity="jarvis", purpose="response")
            self.assertEqual(route["provider"], "fish_audio_jarvis_female", "Voice flipped away from Fish female on quota error!")

            colors = identity_manager.get_color_state()
            self.assertEqual(colors["orb_color"], "blue")
            self.assertEqual(colors["hud_color"], "blue")
        finally:
            ai_failover.gemini_breaker.allow_request = orig_gem_allow
            ai_failover.groq_breaker.allow_request = orig_groq_allow

    def test_06_sudden_disconnect_reconnect_and_offline_both_identities(self) -> None:
        from app.phase11.local_llm import local_llm_engine
        from app.phase16.connectivity import ConnectivityMonitor
        from app.phase16.identity import identity_manager
        from app.phase16.voice_engine import dual_voice_engine

        # Unit-test hysteresis on isolated monitor (2 fails -> offline; 1 success -> online)
        mon = ConnectivityMonitor(poll_interval_sec=10.0, fail_threshold=2)
        mon.set_probe_fn(lambda: (False, 0.0, "sim_drop"))
        s1 = mon.probe_now(force=True)
        self.assertTrue(s1["internet_online"], "Single blip must not flap offline")
        s2 = mon.probe_now(force=True)
        self.assertFalse(s2["internet_online"], "2nd consecutive failure must transition offline")
        mon.set_probe_fn(lambda: (True, 12.0, "1.1.1.1:443"))
        s3 = mon.probe_now(force=True)
        self.assertTrue(s3["internet_online"], "First probe success must recover online immediately")

        # Global disconnect test: identity MUST stay JARVIS (never auto-switch to ULTRON!)
        from app.phase16.connectivity import connectivity_monitor

        identity_manager.set_identity("jarvis", source="test_drop")
        connectivity_monitor.set_override("offline")
        self.assertTrue(local_llm_engine.is_effectively_offline())
        self.assertEqual(identity_manager.get_identity(), "jarvis", "Internet loss MUST NEVER auto-switch identity to ULTRON!")
        c_j_off = identity_manager.get_color_state()
        self.assertEqual(c_j_off["orb_color"], "red")
        self.assertEqual(c_j_off["hud_color"], "blue")
        r_j_off = dual_voice_engine.select_route(identity="jarvis", purpose="response")
        self.assertEqual(r_j_off["provider"], "sapi5_jarvis_offline_male")

        # ULTRON offline also stays red/red + SAPI5 David+FX
        identity_manager.set_identity("ultron", source="test_drop_ultron")
        c_u_off = identity_manager.get_color_state()
        self.assertEqual(c_u_off["orb_color"], "red")
        self.assertEqual(c_u_off["hud_color"], "red")
        r_u_off = dual_voice_engine.select_route(identity="ultron", purpose="response")
        self.assertEqual(r_u_off["provider"], "sapi5_ultron_offline_fx")

        # Offline identity switch via unified chat works without cloud calls
        r_sw = self.client.post("/api/chat", headers=self.headers, json={"prompt": "switch to jarvis", "history": []})
        self.assertEqual(r_sw.status_code, 200)
        self.assertEqual(identity_manager.get_identity(), "jarvis")

        # Reconnect cleanly
        connectivity_monitor.set_override("online")
        self.assertFalse(local_llm_engine.is_effectively_offline())
        c_j_on = identity_manager.get_color_state()
        self.assertEqual(c_j_on["orb_color"], "blue")
        self.assertEqual(c_j_on["hud_color"], "blue")

    def test_07_real_pyqt6_orb_snapshots_and_live_rss(self) -> None:
        from app.phase16.desktop_orb import orb_manager

        orb_script = BACKEND_DIR / "app" / "phase16" / "desktop_orb.py"
        # Capture all 4 exact colour-matrix states as real PyQt6 widget screenshots
        states = [
            ("jarvis", 1, "idle", "orb_jarvis_online.png"),
            ("jarvis", 0, "idle", "orb_jarvis_offline.png"),
            ("ultron", 1, "speaking", "orb_ultron_online.png"),
            ("ultron", 0, "thinking", "orb_ultron_offline.png"),
        ]
        for ident, online, phase, fname in states:
            out_png = SNAP_DIR / fname
            proc = subprocess.run(
                [
                    sys.executable, str(orb_script),
                    "--identity", ident,
                    "--online", str(online),
                    "--state", phase,
                    "--snapshot", str(out_png),
                    "--exit-after-snap",
                ],
                cwd=str(BACKEND_DIR),
                timeout=15,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"Orb snap failed ({fname}): {proc.stderr}")
            self.assertTrue(out_png.exists() and out_png.stat().st_size > 1500)

        # Verify pixel colour sanity on captured PyQt6 orbs (blue vs red dominance)
        from PIL import Image
        import numpy as np

        def _dom_color(path: Path) -> str:
            arr = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
            # Focus on center core pixels (avoid dark pill text)
            center = arr[25:80, 25:80]
            return "red" if float(center[:, :, 0].mean()) > float(center[:, :, 2].mean()) + 15 else "blue"

        self.assertEqual(_dom_color(SNAP_DIR / "orb_jarvis_online.png"), "blue")
        self.assertEqual(_dom_color(SNAP_DIR / "orb_jarvis_offline.png"), "red")
        self.assertEqual(_dom_color(SNAP_DIR / "orb_ultron_online.png"), "red")
        self.assertEqual(_dom_color(SNAP_DIR / "orb_ultron_offline.png"), "red")

        # Live background orb subprocess start -> RSS measurement -> zero mic -> clean stop
        r_start = self.client.post("/api/phase16/orb/start", headers=self.headers)
        self.assertEqual(r_start.status_code, 200)
        time.sleep(1.5)
        st = orb_manager.get_status()
        self.assertTrue(st["running"], "Floating orb process failed to stay alive")
        self.assertFalse(st["mic_listener"], "Orb MUST NOT own a second microphone listener")
        print(f"ORB_LIVE_STATUS: pid={st['pid']} rss_mb={st['rss_mb']} mic_listener={st['mic_listener']}")
        (SNAP_DIR / "orb_runtime.json").write_text(json.dumps(st, indent=2), encoding="utf-8")
        r_stop = self.client.post("/api/phase16/orb/stop", headers=self.headers)
        self.assertEqual(r_stop.status_code, 200)
        self.assertFalse(orb_manager.is_running())

    def test_08_security_auth_and_estop(self) -> None:
        from app.security.gateway import security_gateway

        # Missing control token must be rejected (403) when auth enforcement is active
        unauth = self.client.post(
            "/api/phase16/identity",
            headers={"X-Jarvis-Enforce-Auth": "1"},
            json={"identity": "ultron"},
        )
        self.assertIn(unauth.status_code, (401, 403))

        # Emergency Stop blocks identity switching via REST & voice
        security_gateway.emergency_stop(source="test_phase16_estop")
        try:
            blk = self.client.post("/api/phase16/identity", headers=self.headers, json={"identity": "ultron"})
            self.assertEqual(blk.status_code, 403)
            blk_chat = self.client.post("/api/chat", headers=self.headers, json={"prompt": "switch to ultron", "history": []})
            self.assertEqual(blk_chat.status_code, 200)
            self.assertEqual(blk_chat.json()["provider"], "security_gateway")
        finally:
            security_gateway.reset_emergency_stop(source="test_phase16_estop_clear")


if __name__ == "__main__":
    unittest.main(verbosity=2)
