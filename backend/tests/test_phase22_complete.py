"""
Phase 22/23 Verification Suite:
  1. English-only STT, identity triggers, fast router, Voice ID & UI checks.
  2. Cloudflare removal & pure local Telegram long polling verification.
  3. Screen capture optimization (OCR singleton + RAM guard).
  4. Fast Groq routing, non-blocking OpenRouter catalog, Fish HTTP pooling & Edge timeout.
  5. Bluetooth / WASAPI audio device enumeration & session boost helper.
  6. Frontend audio playback pipeline contract (FIFO queue, token wait, detached buffer slice).
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient

from app.main import app
from app.phase10.router import model_router
from app.phase12.unified_pipeline import _should_skip_tool_llm_probe
from app.phase16.voice_engine import pick_ultron_edge_voice
from app.phase17.fast_router import fast_command_router
from app.phase17.voice_id import ENROLL_LINES
from app.phase18.free_providers import openrouter_provider
from app.phase19.telegram_bridge import SecureTelegramBridge
from app.phase21.audio_devices import audio_device_manager
from app.phase21.perf_manager import perf_manager
from app.phase4.screen.screen_service import screen_service
from app.security.gateway import security_gateway
from app.services.fish_audio_service import fish_audio_service
from app.services.speech_service import speech_service


class Phase22And23VerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        security_gateway.reset_emergency_stop()

    def test_01_english_only_assistant_and_ui_source(self) -> None:
        self.assertEqual(speech_service.detect_language("hello how are you"), "en")
        self.assertEqual(speech_service.detect_language("నమస్కారం"), "en")
        self.assertEqual(pick_ultron_edge_voice("any text"), "en-US-ChristopherNeural")
        self.assertEqual(len(ENROLL_LINES), 3)
        for item in ENROLL_LINES:
            self.assertEqual(item.get("lang"), "en")
            txt = str(item.get("text") or "").lower()
            self.assertNotIn("ippudu", txt)
            self.assertNotIn("cheyi", txt)
        self.assertIsNone(fast_command_router.classify("ippudu time entha")[0])
        self.assertIsNone(fast_command_router.classify("chrome open cheyi")[0])
        self.assertEqual(fast_command_router.classify("what time is it")[0], "current_time")

        fe_src = BACKEND_DIR.parent / "frontend" / "src"
        hud_txt = (fe_src / "ui" / "Hud.tsx").read_text(encoding="utf-8")
        conv_txt = (fe_src / "ui" / "ConversationPanel.tsx").read_text(encoding="utf-8")
        voice_txt = (fe_src / "lib" / "voice.ts").read_text(encoding="utf-8")
        scene_txt = (fe_src / "scene" / "Scene.tsx").read_text(encoding="utf-8")
        self.assertNotIn("te-IN", hud_txt)
        self.assertNotIn("onCycleVoiceLang", hud_txt)
        self.assertNotIn("Telugu", conv_txt)
        self.assertIn("chat-dock", conv_txt)
        self.assertIn("onToggleMic", conv_txt)
        self.assertNotIn("te-IN", voice_txt)
        self.assertIn('frameloop="demand"', scene_txt)
        self.assertIn("AdaptiveFramePacer", scene_txt)

    def test_02_cloudflare_removed_and_audio_pipeline_hardened(self) -> None:
        self.assertFalse((BACKEND_DIR / "cloudflare_worker").exists())
        self.assertFalse((BACKEND_DIR / "app" / "phase22" / "hybrid_telegram.py").exists())

        fe_src = BACKEND_DIR.parent / "frontend" / "src"
        aud_txt = (fe_src / "services" / "audioService.ts").read_text(encoding="utf-8")
        tts_txt = (fe_src / "lib" / "tts.ts").read_text(encoding="utf-8")
        app_txt = (fe_src / "App.tsx").read_text(encoding="utf-8")
        ctrl_txt = (fe_src / "services" / "controlAuth.ts").read_text(encoding="utf-8")
        ws_mgr = (BACKEND_DIR / "app" / "websocket" / "manager.py").read_text(encoding="utf-8")

        self.assertIn("enqueueBase64", aud_txt)
        self.assertIn("buffer.slice(0)", aud_txt)
        self.assertIn("verifyAndApplySink", aud_txt)
        self.assertIn("speakBrowserFallback", aud_txt)
        self.assertIn("fetchAudioResult", tts_txt)
        self.assertIn("waitForControlToken", ctrl_txt)
        self.assertIn("waitForControlToken", app_txt)
        self.assertIn("enqueueBase64", app_txt)
        self.assertIn("_queue_sentence_tts", ws_mgr)
        self.assertIn("import re", ws_mgr)
        self.assertTrue(hasattr(fish_audio_service, "_get_client"))

    def test_03_pure_chat_skips_tool_probe_and_openrouter_nonblocking(self) -> None:
        self.assertTrue(_should_skip_tool_llm_probe("What is photosynthesis?", None, None))
        self.assertTrue(_should_skip_tool_llm_probe("Explain Newton's second law concisely.", None, None))
        self.assertFalse(_should_skip_tool_llm_probe("Open Notepad and write hello", None, None))
        self.assertFalse(_should_skip_tool_llm_probe("Check my unread Gmail emails", None, None))

        t0 = time.perf_counter()
        with patch.object(openrouter_provider, "_bg_refresh_catalog") as bg:
            cat = openrouter_provider.get_verified_free_catalog()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertGreater(len(cat), 0)
            self.assertLess(elapsed_ms, 50.0)
            # Catalog call must return immediately without blocking on HTTP
            self.assertTrue(bg.called or bool(openrouter_provider._live_free_catalog))

        dec = model_router.route_query("What is two plus two?", preferred_provider="auto")
        if model_router._live_availability().get("groq_ready"):
            self.assertEqual(dec.selected_provider, "groq")

    def test_04_screen_capture_and_audio_session_helper(self) -> None:
        t0 = time.perf_counter()
        cap1 = screen_service.capture_screenshot(redact_ocr=False)
        fast_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(cap1.get("success"), f"Screen capture failed: {cap1}")
        self.assertLess(fast_ms, 2000.0)

        snap = perf_manager.get_telemetry(include_processes=False)
        self.assertIn(snap["active_profile"], ("balanced", "lightweight", "performance", "critical"))

        info = audio_device_manager.enumerate_devices()
        self.assertIn("inputs", info)
        self.assertIn("outputs", info)
        boost = audio_device_manager.boost_audio_sessions(min_master_pct=None)
        self.assertTrue(boost.get("success"), f"WASAPI session helper failed: {boost}")

    def test_05_local_telegram_polling_offset_and_lock(self) -> None:
        dummy_uid = 1000000001
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "tg_state.json"
            bridge = SecureTelegramBridge(state_path=sp)
            bridge._transport_fn = lambda method, fmt, payload: {"ok": True}
            bridge.configure_pairing(user_id=dummy_uid, chat_id=dummy_uid, enabled=True, remote_control_enabled=False)

            now = time.time()
            expired_upd = {
                "update_id": 5001,
                "message": {
                    "date": int(now - 600),
                    "chat": {"id": dummy_uid, "type": "private"},
                    "from": {"id": dummy_uid, "is_bot": False},
                    "text": "old message",
                },
            }
            res1 = asyncio.run(bridge.process_update_async(expired_upd, now_ts=now, send_reply=False))
            self.assertFalse(res1["accepted"])
            self.assertEqual(res1["reason"], "expired_message")
            self.assertEqual(bridge._last_update_id, 5001)

            grp_upd = {
                "update_id": 5002,
                "message": {
                    "date": int(now),
                    "chat": {"id": -1001, "type": "group"},
                    "from": {"id": dummy_uid, "is_bot": False},
                    "text": "hi",
                },
            }
            res2 = asyncio.run(bridge.process_update_async(grp_upd, now_ts=now, send_reply=False))
            self.assertEqual(res2["reason"], "group_rejected")
            self.assertEqual(bridge._last_update_id, 5002)

            res_dup = asyncio.run(bridge.process_update_async(grp_upd, now_ts=now, send_reply=False))
            self.assertEqual(res_dup["reason"], "duplicate_update")

            st = bridge.get_status()
            self.assertEqual(st["transport"], "long_polling_getUpdates")
            self.assertNotIn("hybrid_webhook_mode", st)

            bridge._poll_lock_path.write_text(json.dumps({"pid": 1, "started_at": now}), encoding="utf-8")
            with patch("psutil.pid_exists", return_value=True), patch("psutil.Process") as mock_proc:
                mock_proc.return_value.name.return_value = "python.exe"
                ok_lock, msg = bridge._acquire_poll_lock()
                self.assertFalse(ok_lock)
                self.assertIn("PID 1", msg)
            bridge._poll_lock_path.unlink(missing_ok=True)

    def test_06_phase22_routes_and_auth(self) -> None:
        client = TestClient(app)
        r1 = client.get("/api/phase22/metrics")
        self.assertEqual(r1.status_code, 200)
        body = r1.json()
        self.assertIn("performance", body)
        self.assertIn("telegram", body)
        self.assertNotIn("hybrid_relay", body)
        # Cloudflare hybrid route must be completely removed
        r_gone = client.get("/api/phase22/telegram/hybrid/status")
        self.assertEqual(r_gone.status_code, 404)
        # Auth enforcement
        r_unauth = client.get("/api/phase22/metrics", headers={"X-Jarvis-Enforce-Auth": "1"})
        self.assertEqual(r_unauth.status_code, 403)
        # Audio test-voice locked to English-only
        r_te = client.get("/api/audio/test-voice?lang=te")
        self.assertEqual(r_te.status_code, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
