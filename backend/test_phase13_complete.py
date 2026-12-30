"""
JARVIS Phase 13 Comprehensive End-to-End Verification Suite.

Tests real audio synthesis -> 16 kHz PCM16 WebSocket streaming -> EarlyTranscriber
pause detection -> read-only SpeculativePlanner -> automatic utterance completion ->
UtteranceDedupGuard -> English/Telugu/Tenglish interruption -> Bluetooth profile
inspection (read-only) -> Phase 14 change-based screen observer -> offline Whisper
streaming -> Emergency Stop enforcement across all interfaces.

Note: Uses synthesized SAPI5 WAV & Fish Audio MP3 audio converted to PCM16 rather
than physical room microphone capture. Physical mic/Bluetooth ear-test requires user verification.
"""

from __future__ import annotations

import asyncio
import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.phase10.offline import offline_intelligence
from app.phase13.audio_stream import get_audio_profile_status, streaming_audio_manager
from app.phase13.change_observer import screen_change_observer
from app.phase13.interruption import detect_interruption_intent, global_escape_hook
from app.phase13.speculative_planner import is_utterance_syntactically_complete, speculative_planner
from app.security.gateway import security_gateway
from app.services.fish_audio_service import fish_audio_service


def _audio_bytes_to_pcm16(audio_bytes: bytes) -> np.ndarray:
    f32 = offline_intelligence._decode_audio_to_float32_16k(audio_bytes)
    return np.clip(f32 * 32767.0, -32768, 32767).astype(np.int16)


def _chunk_b64(pcm: np.ndarray, chunk_samples: int = 1600):
    for i in range(0, len(pcm), chunk_samples):
        sl = pcm[i : i + chunk_samples]
        yield base64.b64encode(sl.tobytes()).decode("utf-8")


def _drain_ws_until(ws, target_types: set[str], max_msgs: int = 40):
    seen = []
    for _ in range(max_msgs):
        ev = ws.receive_json()
        seen.append(ev)
        if ev.get("type") in target_types:
            return ev, seen
    return None, seen


class TestPhase13Complete(unittest.TestCase):
    def setUp(self):
        security_gateway.reset_emergency_stop(source="p13_setup")
        screen_change_observer.disable(reason="test_setup")

    def tearDown(self):
        screen_change_observer.disable(reason="test_teardown")
        global_escape_hook.stop()
        security_gateway.reset_emergency_stop(source="p13_teardown")

    def test_01_streaming_pcm_early_transcriber_en_and_telugu(self):
        wav_en = offline_intelligence.synthesize_offline_tts_wav("What time is it right now in Hyderabad?")
        pcm_en = _audio_bytes_to_pcm16(wav_en)
        self.assertGreater(len(pcm_en), 8000)

        silence_350ms = np.zeros(int(16000 * 0.35), dtype=np.int16)
        silence_700ms = np.zeros(int(16000 * 0.70), dtype=np.int16)

        with TestClient(app) as client:
            with client.websocket_connect("/ws") as ws:
                conn = ws.receive_json()
                self.assertEqual(conn.get("type"), "connection")
                self.assertIn("phase13_status", conn)
                self.assertTrue(bool(conn.get("control_token")))

                utt_id = "p13_en_stream_01"
                ws.send_json({"type": "audio_stream_start", "payload": {"utterance_id": utt_id, "language": "auto", "mode": "ptt"}})
                ready = ws.receive_json()
                self.assertEqual(ready.get("type"), "audio_stream_ready")

                # Feed voiced speech chunks
                for ch_b64 in _chunk_b64(pcm_en, 1600):
                    ws.send_json({"type": "audio_stream_chunk", "payload": {"utterance_id": utt_id, "pcm16_b64": ch_b64, "sample_rate": 16000, "auto_respond": True}})

                # Feed natural pause (>= 250ms) -> triggers EarlyTranscriber partial + speculative plan
                for ch_b64 in _chunk_b64(silence_350ms, 1600):
                    ws.send_json({"type": "audio_stream_chunk", "payload": {"utterance_id": utt_id, "pcm16_b64": ch_b64, "sample_rate": 16000, "auto_respond": True}})

                got_partial, seen1 = _drain_ws_until(ws, {"stt_partial", "stt_final"}, max_msgs=12)
                self.assertIsNotNone(got_partial, f"Expected stt_partial during pause, got: {seen1}")
                self.assertTrue(got_partial.get("text"), got_partial)
                if got_partial.get("type") == "stt_partial":
                    self.assertTrue(got_partial.get("early_pause"))
                    self.assertIn("hyderabad", got_partial["text"].lower())

                # Continue silence -> automatic utterance completion & execution (NO extra audio_stream_end needed!)
                for ch_b64 in _chunk_b64(silence_700ms, 1600):
                    ws.send_json({"type": "audio_stream_chunk", "payload": {"utterance_id": utt_id, "pcm16_b64": ch_b64, "sample_rate": 16000, "auto_respond": True}})

                # Collect stream_end from unified pipeline response
                ev_end, seen2 = _drain_ws_until(ws, {"stream_end"}, max_msgs=30)
                self.assertIsNotNone(ev_end, f"Expected stream_end after auto-finalize: {seen2}")
                full_txt = str(ev_end.get("full_text") or "")
                self.assertIn("hyderabad", full_txt.lower())
                print(f"\n[P13 EN Stream] partial={got_partial.get('text')!r} reply={full_txt[:90]!r}")

                # Verify Fish Audio Telugu/Tenglish MP3 streamed as PCM16
                if fish_audio_service.is_available:
                    te_mp3 = asyncio.run(fish_audio_service.generate_speech("Hyderabad lo ipudu samayam entha?"))
                    pcm_te = _audio_bytes_to_pcm16(te_mp3)
                    utt_te = "p13_te_stream_01"
                    ws.send_json({"type": "audio_stream_start", "payload": {"utterance_id": utt_te, "language": "auto", "mode": "ptt"}})
                    _drain_ws_until(ws, {"audio_stream_ready"}, max_msgs=10)
                    for ch_b64 in _chunk_b64(np.concatenate([pcm_te, silence_350ms]), 1600):
                        ws.send_json({"type": "audio_stream_chunk", "payload": {"utterance_id": utt_te, "pcm16_b64": ch_b64, "sample_rate": 16000, "auto_respond": True}})
                    ws.send_json({"type": "audio_stream_end", "payload": {"utterance_id": utt_te, "auto_respond": True}})
                    te_final, te_seen = _drain_ws_until(ws, {"stt_final"}, max_msgs=15)
                    self.assertIsNotNone(te_final, f"Expected Telugu stt_final: {te_seen}")
                    print(f"[P13 TE Stream] text={te_final.get('text')!r} lang={te_final.get('language')} reused={te_final.get('reused_early_transcript')}")

    def test_02_speculative_planner_blocks_partial_side_effects_and_dedups(self):
        # 1. Incomplete clause detection
        self.assertFalse(is_utterance_syntactically_complete("Open Chrome and"))
        self.assertFalse(is_utterance_syntactically_complete("WhatsApp lo"))
        self.assertTrue(is_utterance_syntactically_complete("Open Chrome cleanly"))

        # 2. Partial side-effecting speech must ALWAYS set side_effect_blocked=True
        p_partial = speculative_planner.plan(
            "Send a WhatsApp message to",
            utterance_id="p13_spec_01",
            revision=1,
            is_final=False,
            warm_read_only=True,
        )
        self.assertTrue(p_partial.is_side_effecting)
        self.assertTrue(p_partial.side_effect_blocked)

        p_partial2 = speculative_planner.plan(
            "Delete all lines in Notepad",
            utterance_id="p13_spec_02",
            revision=1,
            is_final=False,
            warm_read_only=True,
        )
        self.assertTrue(p_partial2.side_effect_blocked)

        # 3. Duplicate utterance_id & duplicate rapid transcript prevention on WS
        with TestClient(app) as client:
            with client.websocket_connect("/ws") as ws:
                ws.receive_json()
                ws.send_json({"type": "audio_stream_start", "payload": {"utterance_id": "dup_test_01", "language": "en", "mode": "ptt"}})
                ws.receive_json()
                ws.send_json({"type": "audio_stream_end", "payload": {"utterance_id": "dup_test_01", "commit_text": "what is 15 * 4", "auto_respond": True}})
                ev_end, _ = _drain_ws_until(ws, {"stream_end"}, max_msgs=15)
                self.assertIsNotNone(ev_end)
                self.assertIn("60", str(ev_end.get("full_text")))

                # Re-send SAME transcript under a new utterance_id immediately (simulating reconnect/correction)
                prev_dups = speculative_planner.dedup.prevented_duplicates
                ws.send_json({"type": "audio_stream_start", "payload": {"utterance_id": "dup_test_02", "language": "en", "mode": "ptt"}})
                _drain_ws_until(ws, {"audio_stream_ready"}, max_msgs=10)
                ws.send_json({"type": "audio_stream_end", "payload": {"utterance_id": "dup_test_02", "commit_text": "what is 15 * 4", "auto_respond": True}})
                ev_dup, dup_seen = _drain_ws_until(ws, {"stt_duplicate_skipped"}, max_msgs=10)
                self.assertIsNotNone(ev_dup, f"Expected duplicate skip, got: {dup_seen}")
                self.assertGreater(speculative_planner.dedup.prevented_duplicates, prev_dups)

    def test_03_multilingual_interruption_and_task_cancel(self):
        # Positive self-interruptions (EN, Telugu script, Tenglish)
        for phrase, exp_lang in [
            ("stop talking", "en"),
            ("wait a second", "en"),
            ("cancel that", "en"),
            ("ఆగు", "te"),
            ("ఆపేయి", "te"),
            ("వద్దు", "te"),
            ("aagu", "en-te"),
            ("aapeyi", "en-te"),
            ("vaddu", "en-te"),
        ]:
            res = detect_interruption_intent(phrase, is_busy=True)
            self.assertTrue(res["is_interruption"], f"Expected interruption for {phrase!r}: {res}")
            self.assertEqual(res["language"], exp_lang)

        # Negative guards: target-specific commands MUST NOT be hijacked
        for cmd in [
            "stop YouTube",
            "pause the song",
            "pause the video",
            "cancel my 5pm reminder",
            "stop the dev server",
            "close Chrome",
        ]:
            res = detect_interruption_intent(cmd, is_busy=True)
            self.assertFalse(res["is_interruption"], f"Must NOT hijack command {cmd!r}: {res}")

        # Real WS active-turn cancellation
        with TestClient(app) as client:
            with client.websocket_connect("/ws") as ws:
                ws.receive_json()
                ws.send_json({"type": "chat", "payload": {"text": "Explain quantum computing in 12 detailed paragraphs."}})
                ws.send_json({"type": "interrupt", "payload": {"reason": "keyboard_escape", "kind": "speech_stop"}})
                ev, seen = _drain_ws_until(ws, {"speech_interrupted"}, max_msgs=15)
                self.assertIsNotNone(ev, f"Expected speech_interrupted: {seen}")

                # Telugu voice/chat interruption while busy
                ws.send_json({"type": "chat", "payload": {"text": "Explain neural networks in detail."}})
                ws.send_json({"type": "chat", "payload": {"text": "ఆపేయి"}})
                ev_te, seen_te = _drain_ws_until(ws, {"speech_interrupted"}, max_msgs=15)
                self.assertIsNotNone(ev_te, f"Expected Telugu speech_interrupted: {seen_te}")

        # Global double-Escape hook starts & stops cleanly
        st = global_escape_hook.start(lambda _r: None)
        self.assertIn("enabled", st)
        global_escape_hook.stop()

    def test_04_bluetooth_profile_and_auth_enforcement(self):
        prof = get_audio_profile_status()
        self.assertFalse(prof["os_settings_modified"])
        self.assertIn("recommended_mode", prof)
        self.assertIn("simultaneous_a2dp_and_bt_mic_supported", prof)

        with TestClient(app) as client:
            # Must enforce control token on Phase 13 endpoints
            r403 = client.get("/api/phase13/status", headers={"X-Jarvis-Enforce-Auth": "1"})
            self.assertEqual(r403.status_code, 403)
            r200 = client.get(
                "/api/phase13/status",
                headers={
                    "X-Jarvis-Control-Token": security_gateway.http_control_token,
                    "X-Jarvis-Enforce-Auth": "1",
                },
            )
            self.assertEqual(r200.status_code, 200)
            body = r200.json()
            self.assertIn("streaming", body)
            self.assertIn("screen_observer", body)
            self.assertIn("audio_profile", body["streaming"])
            print(f"\n[P13 BT Profile] mode={prof['recommended_mode']} bt_endpoints={len(prof['bluetooth_hfp_endpoints_present'])} hfp_active={prof['active_output_is_bluetooth_hfp'] or prof['active_input_is_bluetooth_hfp']}")

    def test_05_change_observer_and_offline_whisper_streaming(self):
        # 1. Change-based screen observer stays OFF until authorized
        img_a = Image.new("RGB", (320, 200), color=(20, 40, 80))
        img_b = Image.new("RGB", (320, 200), color=(220, 80, 40))
        self.assertIsNone(screen_change_observer.ingest_frame(img_a, hwnd=1, title="Notepad", force=True))

        auth_res = screen_change_observer.authorize(source="unit_test")
        self.assertTrue(auth_res["enabled"])

        ev1 = screen_change_observer.ingest_frame(img_a, hwnd=1, title="secret .env - Notepad", force=True)
        self.assertIsNotNone(ev1)
        self.assertNotIn(".env", ev1.window_title.lower())  # sanitized!

        # Duplicate unchanged frame must be skipped
        ev_dup = screen_change_observer.ingest_frame(img_a, hwnd=1, title="Notepad", force=True)
        self.assertIsNone(ev_dup)
        self.assertGreaterEqual(screen_change_observer.get_status()["skipped_unchanged"], 1)

        # Significant visual change emits new event
        ev2 = screen_change_observer.ingest_frame(img_b, hwnd=2, title="Terminal", force=True)
        self.assertIsNotNone(ev2)
        self.assertEqual(ev2.reason, "window_switched")

        # Emergency stop immediately disables & purges observer ring buffer
        security_gateway.emergency_stop(source="p13_test")
        st_after = screen_change_observer.get_status()
        self.assertFalse(st_after["enabled"])
        self.assertEqual(st_after["buffered_frames"], 0)
        security_gateway.reset_emergency_stop(source="p13_test")

        # 2. Offline streaming STT via cached multilingual faster-whisper (zero cloud calls)
        wav_en = offline_intelligence.synthesize_offline_tts_wav("What time is it in Hyderabad?")
        pcm_en = _audio_bytes_to_pcm16(wav_en)
        with patch("app.phase11.local_llm.local_llm_engine.is_effectively_offline", return_value=True):
            streaming_audio_manager.start_utterance("p13_off_01", utterance_id="off_utt_01", language="auto", mode="ptt")
            for ch_b64 in _chunk_b64(pcm_en, 3200):
                asyncio.run(streaming_audio_manager.process_chunk("p13_off_01", pcm16_bytes=base64.b64decode(ch_b64)))
            fin = asyncio.run(streaming_audio_manager.finalize_utterance("p13_off_01"))
            self.assertTrue(fin.get("success"), fin)
            self.assertIn("faster_whisper", str(fin.get("provider")))
            self.assertIn("hyderabad", str(fin.get("text")).lower())
            streaming_audio_manager.drop("p13_off_01")
            print(f"[P13 Offline Stream] provider={fin.get('provider')} stt_ms={fin.get('stt_ms')} text={fin.get('text')!r}")

    def test_06_emergency_stop_blocks_streaming_and_observer(self):
        with TestClient(app) as client:
            r_es = client.post("/api/automation/emergency-stop")
            self.assertEqual(r_es.status_code, 200)
            try:
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({"type": "audio_stream_start", "payload": {"utterance_id": "es_blk_01"}})
                    ev = ws.receive_json()
                    self.assertEqual(ev.get("type"), "audio_stream_error")
                    self.assertIn("emergency stop", str(ev.get("error")).lower())

                r_obs = client.post("/api/phase13/observer/authorize")
                self.assertEqual(r_obs.status_code, 403)
            finally:
                client.post("/api/automation/reset-emergency-stop")


if __name__ == "__main__":
    unittest.main()
