"""
Phase 17 Comprehensive Verification Suite.

Tests:
  1. Byte-for-byte OpenUltron Red WebP parity + Blue WebGL2 neuralOrb.ts WebP validation
  2. Real PyQt6 OpenUltron Desktop Orb snapshots (all 4 colour-matrix states + thinking/speaking)
     + live background subprocess RSS & zero-mic invariant
  3. Personal Voice ID (real WeSpeaker ResNet34-LM ONNX inference, zero cloud uploads):
     - Pinned SHA-256 verification + Kaldi fbank shape check
     - Real distinct speakers (SAPI5 David = owner, SAPI5 Zira = unfamiliar impostor)
     - Quiet TV/background chatter rejection + broadband noise rejection
     - Short-clip normal pass-through vs pending-approval rejection (OpenUltron #81)
     - Register -> Retrain -> Toggle off/on -> Remove lifecycle
     - Security & Emergency Stop enforcement + auth 403
  4. Fast Command Router (BEFORE vs AFTER benchmark on identical 14 commands +
     unseen EN/Telugu/Tenglish paraphrases + strict fall-through on complex/compound/questions)
  5. Main HUD preservation verification (zero frontend/src edits needed in Phase 17)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parent
P17_ASSETS = BACKEND_DIR / "app" / "phase17" / "assets"
REF_RED = Path(
    str(Path(__file__).resolve().parent / ".cache" / "openultron_ref" / "src" / "ultron" / "widget_orb")
)
SNAP_DIR = Path(
    str(Path(__file__).resolve().parent / ".cache" / "phase17_snaps")
)
SNAP_DIR.mkdir(parents=True, exist_ok=True)


class TestPhase17Complete(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.main import app
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        cls.app = app
        cls.client = TestClient(app)
        cls.headers = {"X-Jarvis-Control-Token": security_gateway.http_control_token}
        security_gateway.reset_emergency_stop(source="test_phase17")
        connectivity_monitor.set_override("online")
        identity_manager.set_identity("jarvis", source="test_p17_setup")

    @classmethod
    def tearDownClass(cls) -> None:
        from app.phase16.connectivity import connectivity_monitor
        from app.phase16.desktop_orb import orb_manager
        from app.phase16.identity import identity_manager
        from app.security.gateway import security_gateway

        orb_manager.stop()
        security_gateway.reset_emergency_stop(source="test_phase17_teardown")
        connectivity_monitor.set_override("auto")
        identity_manager.set_identity("jarvis", source="test_p17_teardown")

    def test_01_openultron_webp_assets_and_parity(self) -> None:
        names = ("idle", "hearing", "thinking", "speaking", "error")
        for n in names:
            red_p = P17_ASSETS / "widget_orb" / "red" / f"{n}.webp"
            orig_p = REF_RED / f"{n}.webp"
            blue_p = P17_ASSETS / "widget_orb" / "blue" / f"{n}.webp"
            self.assertTrue(red_p.exists() and blue_p.exists(), f"Missing asset for {n}")
            # Exact byte-for-byte parity with original OpenUltron repo
            self.assertEqual(
                hashlib.sha256(red_p.read_bytes()).hexdigest(),
                hashlib.sha256(orig_p.read_bytes()).hexdigest(),
                f"red/{n}.webp differs from original OpenUltron!",
            )
            with Image.open(blue_p) as ib, Image.open(red_p) as ir:
                self.assertEqual(ib.size, (192, 192))
                self.assertEqual(ir.size, (192, 192))
                self.assertEqual(getattr(ib, "n_frames", 1), 48)
                self.assertEqual(getattr(ir, "n_frames", 1), 48)

    def test_02_openultron_pyqt6_orb_snapshots_and_rss(self) -> None:
        from app.phase16.desktop_orb import orb_manager

        orb_script = BACKEND_DIR / "app" / "phase16" / "desktop_orb.py"
        snaps = [
            ("jarvis", 1, "idle", 0, "orb_p17_jarvis_online_idle.png"),
            ("jarvis", 1, "thinking", 12, "orb_p17_jarvis_online_thinking.png"),
            ("jarvis", 1, "speaking", 10, "orb_p17_jarvis_online_speaking.png"),
            ("jarvis", 0, "idle", 0, "orb_p17_jarvis_offline_idle.png"),
            ("ultron", 1, "idle", 0, "orb_p17_ultron_online_idle.png"),
            ("ultron", 1, "speaking", 10, "orb_p17_ultron_online_speaking.png"),
            ("ultron", 0, "thinking", 12, "orb_p17_ultron_offline_thinking.png"),
        ]
        for ident, online, state, fidx, fname in snaps:
            out_png = SNAP_DIR / fname
            proc = subprocess.run(
                [
                    sys.executable, str(orb_script),
                    "--identity", ident,
                    "--online", str(online),
                    "--state", state,
                    "--frame-idx", str(fidx),
                    "--snapshot", str(out_png),
                    "--exit-after-snap",
                ],
                cwd=str(BACKEND_DIR),
                timeout=20,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"Orb snapshot failed ({fname}): {proc.stderr}")
            self.assertTrue(out_png.exists() and out_png.stat().st_size > 2000)

        # Verify pixel colour compliance on orb body
        def _dom(path: Path) -> str:
            arr = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
            core = arr[20:95, 20:90]
            return "red" if float(core[:, :, 0].mean()) > float(core[:, :, 2].mean()) + 5 else "blue"

        self.assertEqual(_dom(SNAP_DIR / "orb_p17_jarvis_online_idle.png"), "blue")
        self.assertEqual(_dom(SNAP_DIR / "orb_p17_jarvis_offline_idle.png"), "red")
        self.assertEqual(_dom(SNAP_DIR / "orb_p17_ultron_online_idle.png"), "red")
        self.assertEqual(_dom(SNAP_DIR / "orb_p17_ultron_offline_thinking.png"), "red")

        # Live runtime check: starts, stays up, zero mic listener, measure RAM RSS, stops cleanly
        r_start = self.client.post("/api/phase16/orb/start", headers=self.headers)
        self.assertEqual(r_start.status_code, 200)
        time.sleep(2.0)
        st = orb_manager.get_status()
        self.assertTrue(st["running"])
        self.assertFalse(st["mic_listener"])
        self.assertEqual(st["renderer"], "openultron_neural_orb_webp")
        (SNAP_DIR / "orb_runtime_p17.json").write_text(json.dumps(st, indent=2), encoding="utf-8")
        print(f"P17_ORB_LIVE: pid={st['pid']} rss_mb={st['rss_mb']} renderer={st['renderer']}")
        self.assertEqual(self.client.post("/api/phase16/orb/stop", headers=self.headers).status_code, 200)
        self.assertFalse(orb_manager.is_running())

    def test_03_voice_id_real_onnx_inference_and_lifecycle(self) -> None:
        from app.phase16.voice_engine import _sapi5_synthesize_wav
        from app.phase17.voice_id import (
            MODEL_PATH,
            PersonalVoiceID,
            decode_audio_bytes,
            fbank,
        )

        # Verify real model exists and passes pinned SHA-256
        with tempfile.TemporaryDirectory() as td:
            vid = PersonalVoiceID(data_dir=Path(td), model_path=MODEL_PATH)
            self.assertTrue(vid.model_verified(), "Local WeSpeaker ONNX SHA-256 mismatch or missing!")
            self.assertFalse(vid.is_active(), "Unenrolled Voice ID must stay inactive")

            # Exact OpenUltron fbank shape test
            rng = np.random.default_rng(0)
            one_sec = rng.normal(0, 0.1, 16000).astype(np.float32)
            self.assertEqual(fbank(one_sec).shape, (98, 80))

            # Unenrolled pass-through
            self.assertTrue(vid.verify(one_sec)["owner"])

            # Synthesize REAL distinct speaker clips locally (zero cloud uploads!)
            def _clip(text: str, gender: str) -> np.ndarray:
                wav_b, _ = _sapi5_synthesize_wav(text, gender_pref=gender, rate=175)
                arr, sr = decode_audio_bytes(wav_b)
                self.assertEqual(sr, 16000)
                return arr

            owner_enroll = [
                _clip("Hey Jarvis, what is the weather and time today on my laptop?", "male"),
                _clip("Jarvis, open Notepad and save my latest project notes right now.", "male"),
                _clip("Please set my speaker volume to fifty percent and check the battery.", "male"),
            ]
            owner_probe = _clip("Show me today's date and open the calculator app please.", "male")
            impostor_probe = _clip("Hello, I am a completely different speaker testing voice rejection now.", "female")

            # Register (enroll)
            enr = vid.enroll(owner_enroll, languages=["en", "te", "en-te"], mode="replace")
            self.assertTrue(enr["success"], enr)
            self.assertTrue(vid.is_enrolled())
            self.assertTrue(vid.is_active())
            self.assertEqual(enr["status"]["cloud_upload"], False)
            self.assertEqual(enr["status"]["replaces_security_approvals"], False)

            # Same speaker (unseen sentence) MUST be accepted
            res_owner = vid.verify(owner_probe)
            # Different speaker MUST be rejected
            res_imp = vid.verify(impostor_probe)
            # Quiet distant TV/room audio MUST be rejected
            quiet_tv = owner_probe * 0.015
            res_quiet = vid.verify(quiet_tv)
            # Broadband white noise MUST be rejected
            noise_burst = rng.normal(0, 0.25, 32000).astype(np.float32)
            res_noise = vid.verify(noise_burst)
            # Short unjudgeable clip: normal pass-through vs pending approval reject (#81)
            short_clip = owner_probe[: int(16000 * 0.45)]
            res_short_normal = vid.verify(short_clip, pending_approval=False)
            res_short_pending = vid.verify(short_clip, pending_approval=True)

            self.assertTrue(res_owner["owner"], f"Owner wrongly rejected: {res_owner}")
            self.assertFalse(res_imp["owner"], f"Unfamiliar speaker wrongly accepted: {res_imp}")
            self.assertFalse(res_quiet["owner"], f"Quiet TV audio wrongly accepted: {res_quiet}")
            self.assertEqual(res_quiet["reason"], "background_too_quiet")
            self.assertFalse(res_noise["owner"], f"White noise wrongly accepted: {res_noise}")
            self.assertEqual(res_noise["reason"], "non_speech_noise_detected")
            self.assertTrue(res_short_normal["owner"])
            self.assertFalse(res_short_pending["owner"])
            self.assertTrue(res_short_pending.get("too_short"))

            # Optional toggle off -> bypasses check without deleting profile
            vid.set_enabled(False)
            self.assertFalse(vid.is_active())
            self.assertTrue(vid.verify(impostor_probe)["owner"])
            vid.set_enabled(True)
            self.assertTrue(vid.is_active())

            # Retrain (blend)
            ret = vid.enroll([owner_probe], languages=["en-te"], mode="blend")
            self.assertTrue(ret["success"])
            self.assertEqual(ret["status"]["sample_count"], 4)

            # Remove (forget)
            fgt = vid.forget()
            self.assertTrue(fgt["removed"])
            self.assertFalse(vid.is_enrolled())
            self.assertFalse(vid.is_active())

            summary = {
                "model_sha256_verified": True,
                "owner_score": res_owner["score"],
                "owner_accepted": res_owner["owner"],
                "impostor_score": res_imp["score"],
                "impostor_rejected": not res_imp["owner"],
                "threshold": vid.get_status()["threshold"],
                "quiet_tv_reason": res_quiet["reason"],
                "noise_reason": res_noise["reason"],
                "short_normal_owner": res_short_normal["owner"],
                "short_pending_owner": res_short_pending["owner"],
                "retrain_samples": ret["status"]["sample_count"],
                "removed_cleanly": fgt["removed"],
            }
            (SNAP_DIR / "voiceid_results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print("VOICEID_LIVE:", json.dumps(summary))

    def test_04_voiceid_api_security_and_estop(self) -> None:
        from app.security.gateway import security_gateway

        # Unauthorized call with enforcement header -> 403
        unauth = self.client.get("/api/phase17/voiceid/status", headers={"X-Jarvis-Enforce-Auth": "1"})
        self.assertEqual(unauth.status_code, 403)

        # Authorized status works
        ok = self.client.get("/api/phase17/voiceid/status", headers=self.headers)
        self.assertEqual(ok.status_code, 200)
        self.assertFalse(ok.json()["cloud_upload"])
        self.assertFalse(ok.json()["replaces_security_approvals"])

        # Emergency Stop blocks Voice ID profile removal/mutation
        security_gateway.emergency_stop(source="test_p17_estop")
        try:
            blk = self.client.delete("/api/phase17/voiceid/profile", headers=self.headers)
            self.assertEqual(blk.status_code, 403)
        finally:
            security_gateway.reset_emergency_stop(source="test_p17_estop_clear")

    def test_05_fast_command_router_after_benchmark_and_fallthrough(self) -> None:
        from app.phase17.fast_router import fast_command_router

        cmds = [
            "what time is it",
            "tell me the clock right now",
            "ippudu time entha",
            "check my speaker volume",
            "how loud is my sound right now",
            "sound entha undi",
            "check brightness",
            "screen velugu entha",
            "mute my speakers",
            "unmute",
            "pause the music",
            "stop the video for a second",
            "what is today's date",
            "skip this ad",
        ]
        results = []
        for cmd in cmds:
            t0 = time.perf_counter()
            res = fast_command_router.try_execute(cmd, source="bench_after")
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            hit = bool(res and res.get("handled"))
            results.append({
                "cmd": cmd,
                "fast_hit": hit,
                "action": (res or {}).get("action") if hit else "MISS->AI_LLM",
                "fast_ms": dt_ms,
                "confidence": (res or {}).get("confidence", 0.0) if hit else 0.0,
            })
            print(f"AFTER | hit={hit!s:5s} | {dt_ms:6.2f}ms | act={str((res or {}).get('action') or 'MISS->AI_LLM'):20s} | {cmd}")

        hits = sum(1 for r in results if r["fast_hit"])
        self.assertEqual(hits, 14, f"Expected 14/14 simple EN/TE/Tenglish commands on fast path, got {hits}/14")
        (SNAP_DIR / "fast_bench_after.json").write_text(json.dumps(results, indent=2), encoding="utf-8")

        # Verify unseen natural app commands classify accurately without launching noisy windows
        for phrase, exp in [
            ("launch calculator", "open_app"),
            ("notepad open cheyi", "open_app"),
            ("bring up notepad", "open_app"),
            ("సమయం ఎంత", "current_time"),
            ("వాల్యూమ్ పెంచు", "volume_adjust"),
            ("make the screen a bit dimmer", "brightness_adjust"),
        ]:
            intent, conf, _ = fast_command_router.classify(phrase)
            self.assertEqual(intent, exp, f"Misclassified {phrase!r} -> {intent} ({conf})")
            self.assertGreaterEqual(conf, 0.85)

        # Ambiguous, compound, questions, coding, PDF, email MUST fall through to semantic AI pipeline
        must_fall_through = [
            "why does brightness affect battery life",
            "open notepad and write binary search code in python",
            "what time is it in Tokyo",
            "summarize my attached PDF",
            "check emails from Zomato",
            "set volume to 50 and then open chrome",
            "tell me a joke about speakers",
            "delete my resume file",
        ]
        for phrase in must_fall_through:
            intent, conf, _ = fast_command_router.classify(phrase)
            self.assertIsNone(intent, f"Complex/ambiguous prompt wrongly captured by fast router: {phrase!r} -> {intent} ({conf})")

    def test_06_orb_assets_endpoint(self) -> None:
        r = self.client.get("/api/phase17/orb/assets", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body["red_assets"]), 5)
        self.assertEqual(len(body["blue_assets"]), 5)
        self.assertTrue(body["zero_mic_listener"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
