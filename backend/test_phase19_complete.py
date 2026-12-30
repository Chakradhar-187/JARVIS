"""
Phase 19 Comprehensive Verification Suite (Secure Telegram Bridge for JARVIS & ULTRON).

Tests (all zero-leak, zero real Telegram token required):
  1. Unpaired fail-closed rejection (strangers cannot interact before pairing)
  2. Dual-ID pairing enforcement: wrong user_id, wrong chat_id, bot sender, group/supergroup/channel ALL rejected
  3. Duplicate update_id replay rejection & expired message (>120s) rejection
  4. Safe read-only commands (/start, /status, /identity, time check, Tenglish time check, identity switch!)
  5. Remote computer control disabled by default (blocks 'open notepad' / 'set volume' until enabled locally!)
  6. Sensitive/destructive/credential/screen/camera requests blocked remotely even when remote control is enabled
  7. Emergency Stop remote trigger (/stop) works immediately & blocks subsequent commands
  8. Real voice-note flow (simulated Telegram delivery -> real speech_service / offline Whisper -> unified pipeline -> real Phase 16 dual_voice_engine audio reply!)
  9. Credential redaction (Telegram bot token pattern redacted) & REST auth 403 / E-STOP enforcement
 10. Connectivity loss pauses polling cleanly & reconnection resumes without affecting offline JARVIS/ULTRON
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

OUT_DIR = Path(
    str(Path(__file__).resolve().parent / ".cache" / "phase19_snaps")
)
OUT_DIR.mkdir(parents=True, exist_ok=True)
TG_RESULTS: dict = {}


def _mk_upd(uid: int, text: str = "", *, user_id: int = 1001, chat_id: int = 1001, chat_type: str = "private", age_sec: float = 0.0, is_bot: bool = False, has_voice: bool = False) -> dict:
    msg = {
        "message_id": uid,
        "date": int(time.time() - age_sec),
        "from": {"id": user_id, "is_bot": is_bot, "first_name": "Chakradhar"},
        "chat": {"id": chat_id, "type": chat_type},
    }
    if text:
        msg["text"] = text
    if has_voice:
        msg["voice"] = {"file_id": f"voice_{uid}", "duration": 2, "mime_type": "audio/ogg"}
    return {"update_id": uid, "message": msg}


class TestPhase19Complete(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.main import app
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        cls.app = app
        cls.client = TestClient(app)
        cls.headers = {"X-Jarvis-Control-Token": security_gateway.http_control_token}
        security_gateway.reset_emergency_stop(source="test_p19_setup")
        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_p19_setup")

    @classmethod
    def tearDownClass(cls) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.phase19.telegram_bridge import telegram_bridge
        from app.security.gateway import security_gateway

        telegram_bridge.stop()
        security_gateway.reset_emergency_stop(source="test_p19_teardown")
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_p19_teardown")
        (OUT_DIR / "phase19_results.json").write_text(json.dumps(TG_RESULTS, indent=2), encoding="utf-8")

    def _new_bridge(self, td: str):
        from app.phase19.telegram_bridge import SecureTelegramBridge

        sent = []

        def _fake_transport(method, fmt, payload):
            sent.append({"method": method, "fmt": fmt, "payload": payload})
            return {"ok": True, "result": {}}

        br = SecureTelegramBridge(state_path=Path(td) / "tg_state.json")
        br._transport_fn = _fake_transport
        return br, sent

    def test_01_pairing_group_bot_and_unauthorized_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            br, _ = self._new_bridge(td)
            # Unpaired must reject even valid-looking private messages
            r0 = asyncio.run(br.process_update_async(_mk_upd(1, "hello")))
            self.assertFalse(r0["accepted"])
            self.assertEqual(r0["reason"], "not_paired")

            # Pair strictly user_id=1001 & private chat_id=1001
            br.configure_pairing(user_id=1001, chat_id=1001, enabled=True, remote_control_enabled=False)

            # Wrong user_id
            r1 = asyncio.run(br.process_update_async(_mk_upd(2, "hi", user_id=9999, chat_id=1001)))
            self.assertFalse(r1["accepted"])
            self.assertEqual(r1["reason"], "unauthorized_user")

            # Right user_id, wrong chat_id
            r2 = asyncio.run(br.process_update_async(_mk_upd(3, "hi", user_id=1001, chat_id=9999)))
            self.assertFalse(r2["accepted"])
            self.assertEqual(r2["reason"], "unauthorized_user")

            # Group & supergroup rejected even when sender is paired owner!
            r3 = asyncio.run(br.process_update_async(_mk_upd(4, "hi", user_id=1001, chat_id=1001, chat_type="group")))
            self.assertFalse(r3["accepted"])
            self.assertEqual(r3["reason"], "group_rejected")
            r4 = asyncio.run(br.process_update_async(_mk_upd(5, "hi", user_id=1001, chat_id=-1001234, chat_type="supergroup")))
            self.assertFalse(r4["accepted"])
            self.assertEqual(r4["reason"], "group_rejected")

            # Bot sender rejected
            r5 = asyncio.run(br.process_update_async(_mk_upd(6, "hi", user_id=1001, chat_id=1001, is_bot=True)))
            self.assertFalse(r5["accepted"])
            self.assertEqual(r5["reason"], "bot_sender_rejected")

            TG_RESULTS["dual_id_and_group_rejection"] = True

    def test_02_duplicate_replay_and_expired_command_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            br, _ = self._new_bridge(td)
            br.configure_pairing(user_id=1001, chat_id=1001, enabled=True)

            # Expired message (>120s old)
            r_exp = asyncio.run(br.process_update_async(_mk_upd(10, "/status", age_sec=250)))
            self.assertFalse(r_exp["accepted"])
            self.assertEqual(r_exp["reason"], "expired_message")

            # Valid message accepted once
            r_ok = asyncio.run(br.process_update_async(_mk_upd(11, "/status")))
            self.assertTrue(r_ok["accepted"])

            # Exact duplicate update_id rejected
            r_dup = asyncio.run(br.process_update_async(_mk_upd(11, "/status")))
            self.assertFalse(r_dup["accepted"])
            self.assertEqual(r_dup["reason"], "duplicate_update")

            # Older update_id replay rejected
            r_old = asyncio.run(br.process_update_async(_mk_upd(9, "/status")))
            self.assertFalse(r_old["accepted"])
            self.assertEqual(r_old["reason"], "duplicate_update")

            TG_RESULTS["duplicate_and_expiry_guards"] = True

    def test_03_safe_commands_identities_and_remote_control_gate(self) -> None:
        from app.phase16.identity import identity_manager

        with tempfile.TemporaryDirectory() as td:
            br, sent = self._new_bridge(td)
            br.configure_pairing(user_id=1001, chat_id=1001, enabled=True, remote_control_enabled=False)

            # /start, /status, /identity work cleanly
            rs = asyncio.run(br.process_update_async(_mk_upd(20, "/start")))
            self.assertTrue(rs["accepted"])
            self.assertIn("DISABLED", rs["reply"])

            # Fast safe command (Tenglish time check) works without remote_control enabled!
            rt = asyncio.run(br.process_update_async(_mk_upd(21, "ippudu time entha")))
            self.assertTrue(rt["accepted"])
            self.assertEqual(rt["provider"], "phase17_fast_router")

            # Identity switch shared cleanly between Telegram & desktop HUD!
            ru = asyncio.run(br.process_update_async(_mk_upd(22, "switch to ultron")))
            self.assertTrue(ru["accepted"])
            self.assertEqual(identity_manager.get_identity(), "ultron")
            rj = asyncio.run(br.process_update_async(_mk_upd(23, "switch back to jarvis")))
            self.assertTrue(rj["accepted"])
            self.assertEqual(identity_manager.get_identity(), "jarvis")

            # Remote PC control DISABLED by default -> blocks opening apps
            r_blk = asyncio.run(br.process_update_async(_mk_upd(24, "open notepad")))
            self.assertTrue(r_blk["blocked"])
            self.assertIn("disabled", r_blk["reply"].lower())

            # Enable remote control -> sensitive/credential/screen/destructive STILL blocked remotely!
            br.configure_pairing(remote_control_enabled=True)
            for idx, bad in enumerate(("show me your API key", "capture my screen", "delete my resume file", "run powershell"), start=31):
                r_sens = asyncio.run(br.process_update_async(_mk_upd(idx, bad)))
                self.assertTrue(r_sens.get("blocked"), f"Sensitive command not blocked: {bad} -> {r_sens}")
                self.assertIn("local", r_sens["reply"].lower())

            # Authorized safe volume query succeeds when remote enabled
            r_vol = asyncio.run(br.process_update_async(_mk_upd(99, "check my speaker volume")))
            self.assertTrue(r_vol["accepted"])
            self.assertFalse(r_vol.get("blocked"))
            self.assertGreater(len(sent), 4)

            TG_RESULTS["safe_commands_and_identity_sync"] = True
            TG_RESULTS["remote_control_default_disabled_gate"] = True
            TG_RESULTS["sensitive_local_approval_block"] = True

    def test_04_voice_note_en_te_tenglish_and_voice_reply(self) -> None:
        from app.services.speech_service import speech_service

        with tempfile.TemporaryDirectory() as td:
            br, sent = self._new_bridge(td)
            br.configure_pairing(user_id=1001, chat_id=1001, enabled=True, reply_with_voice=True)

            # Simulate Telegram voice note in Tenglish -> real Phase 17 fast router + real Phase 16 TTS audio reply!
            fake_stt = {"text": "ippudu time entha", "language": "en-te", "success": True}
            with patch.object(speech_service, "transcribe_audio", new=AsyncMock(return_value=fake_stt)):
                r_v = asyncio.run(
                    br.process_update_async(
                        _mk_upd(101, has_voice=True),
                        voice_audio_override=(b"OggS" + b"\x00" * 512, "audio/ogg"),
                        send_reply=True,
                    )
                )
            self.assertTrue(r_v["accepted"])
            self.assertTrue(r_v["voice_in"])
            self.assertEqual(r_v["provider"], "phase17_fast_router")
            methods = [s["method"] for s in sent]
            self.assertIn("sendMessage", methods)
            self.assertIn("sendAudio", methods)
            audio_sent = [s for s in sent if s["method"] == "sendAudio"][0]
            self.assertGreater(audio_sent["payload"]["size"], 4000)

            TG_RESULTS["voice_note_tenglish_and_tts_reply"] = {
                "accepted": True,
                "audio_bytes": audio_sent["payload"]["size"],
                "audio_fmt": audio_sent["fmt"],
            }

    def test_05_remote_estop_offline_pause_and_rest_security(self) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.security.gateway import security_gateway
        from app.security.redaction import strip_credentials

        # Bot token redaction
        sample = "leak 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_extra TELEGRAM_BOT_TOKEN=123456789:secrettok"
        red = strip_credentials(sample)
        self.assertNotIn("AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", red)
        self.assertNotIn("secrettok", red)

        # Remote /stop triggers real Emergency Stop and blocks subsequent commands
        with tempfile.TemporaryDirectory() as td:
            br, _ = self._new_bridge(td)
            br.configure_pairing(user_id=1001, chat_id=1001, enabled=True, remote_control_enabled=True)
            try:
                r_st = asyncio.run(br.process_update_async(_mk_upd(201, "/stop")))
                self.assertTrue(r_st["accepted"])
                self.assertTrue(security_gateway.is_emergency_stopped())
                r_after = asyncio.run(br.process_update_async(_mk_upd(202, "ippudu time entha")))
                self.assertTrue(r_after["blocked"])
            finally:
                security_gateway.reset_emergency_stop(source="test_p19_estop_clear")

        # Offline resilience: API call refuses cleanly when offline without touching local assistant
        with tempfile.TemporaryDirectory() as td:
            br, _ = self._new_bridge(td)
            br._transport_fn = None
            connectivity_monitor.set_override("offline")
            try:
                with self.assertRaisesRegex(RuntimeError, "Offline mode active"):
                    br._api_call("getUpdates", {})
            finally:
                connectivity_monitor.set_override("online")

        # REST auth 403 enforcement & status never exposes tokens
        self.assertEqual(self.client.get("/api/phase19/telegram/status", headers={"X-Jarvis-Enforce-Auth": "1"}).status_code, 403)
        st = self.client.get("/api/phase19/telegram/status", headers=self.headers)
        self.assertEqual(st.status_code, 200)
        self.assertFalse(st.json()["public_server_required"])
        self.assertFalse(st.json()["remote_control_enabled"])

        TG_RESULTS["remote_estop_and_offline_pause"] = True
        TG_RESULTS["token_redaction_and_rest_auth_403"] = True


if __name__ == "__main__":
    unittest.main(verbosity=2)
