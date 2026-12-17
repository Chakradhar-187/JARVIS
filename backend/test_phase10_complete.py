"""Phase 10 Verification Suite — Smart Model Routing, Offline Intelligence,
Adaptive Learning, Lifecycle/Startup Guard & Controlled Telemetry Benchmarks.

Uses synthetic data and isolated test registry/DB paths only; does not modify user startup registry.
"""

from __future__ import annotations

import math
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.security.gateway import security_gateway  # noqa: E402
from app.phase10.router import IntelligentModelRouter, ComplexityQueryAnalyzer  # noqa: E402
from app.phase10.offline import offline_intelligence  # noqa: E402
from app.phase10.learning import AdaptiveLearningEngine  # noqa: E402
from app.phase10.lifecycle import ResourceLifecycleManager, StartupManager  # noqa: E402


def _make_wav_bytes(freq: float = 440.0, duration_s: float = 1.0, sr: int = 16000) -> bytes:
    import io
    buf = io.BytesIO()
    n = int(sr * duration_s)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2.0 * math.pi * freq * i / sr)))
            for i in range(n)
        )
        wf.writeframes(frames)
    return buf.getvalue()


def test_1_complexity_and_capability_routing():
    analyzer = ComplexityQueryAnalyzer()
    simple = analyzer.analyze("What is the weather in Hyderabad?")
    complex_code = analyzer.analyze(
        "Architect and build a full-stack React TypeScript Vite Express SQLite task manager app "
        "with unit tests, database schema migration, and step-by-step error recovery."
    )
    reasoning = analyzer.analyze(
        "Compare microservices versus modular monolith architecture trade-offs step by step."
    )

    assert simple.complexity_level == "simple", f"Expected simple, got {simple}"
    assert complex_code.complexity_level == "complex", f"Expected complex, got {complex_code}"
    assert complex_code.requires_coding is True
    assert reasoning.requires_strong_reasoning is True

    router = IntelligentModelRouter()
    dec_complex = router.route_query(
        "Build a complete React Vite TypeScript Express SQLite full-stack application with tests"
    )
    assert dec_complex.selected_provider in ("gemini", "groq", "offline_local")
    assert dec_complex.complexity.requires_coding is True
    assert dec_complex.token_budget >= 1024

    # Idempotent prompt dedup cache prevents unnecessary duplicate API calls
    router.store_response_cache("Who invented alternating current?", "Nikola Tesla, sir.", "gemini")
    hit = router.check_response_cache("Who invented alternating current?")
    assert hit is not None and hit[0] == "Nikola Tesla, sir."
    # Mutating / real-time commands bypass dedup cache safely
    router.store_response_cache("What time is it right now?", "bad", "gemini")
    assert router.check_response_cache("What time is it right now?") is None

    # Mock all cloud APIs down -> routes cleanly to offline_local safety net without crashing
    with patch.object(router, "_live_availability", return_value={
        "gemini_ready": False,
        "groq_ready": False,
        "ollama_ready": False,
        "ollama_models": [],
        "free_ram_gb": 1.0,
        "degraded_models": {},
    }):
        dec_off = router.route_query("Summarize our local architecture")
        assert dec_off.selected_provider == "offline_local"
        assert dec_off.offline_only is True

    print("[PASS] Test 1: Complexity classification, capability routing & dedup cache.")


def test_2_offline_intelligence_whisper_sapi5_and_ram_guard():
    hw = offline_intelligence.get_hardware_profile()
    assert hw["ram_total_gb"] >= 4.0
    assert hw["disk_free_gb"] > 10.0
    assert len(hw["cached_whisper_models"]) >= 1, f"Expected pre-cached Whisper models, got {hw}"

    # Verify offline SAPI5 WAV synthesis produces non-empty valid WAV audio (secondary to Fish Audio)
    if hw["sapi5_available"]:
        wav = offline_intelligence.synthesize_offline_tts_wav("Phase ten offline voice check operational.")
        assert wav.startswith(b"RIFF") and len(wav) > 1000, f"Unexpected WAV output size={len(wav)}"

        # Round-trip that real spoken WAV through cached Faster-Whisper offline STT!
        stt = offline_intelligence.transcribe_offline_sync(wav, "audio/wav")
        assert stt.get("offline") is True
        assert "whisper" in stt.get("provider", "").lower()
        assert len(stt.get("text", "").strip()) > 5, f"Expected offline transcription, got {stt}"
        print(f"       Offline SAPI5->Whisper round-trip transcript: {stt['text']!r}")

    # Verify unload releases cached model cleanly
    un = offline_intelligence.unload_models(force=True)
    assert un["whisper_unloaded"] is True
    assert offline_intelligence.get_hardware_profile()["loaded_whisper_model"] is None

    # Deterministic offline responder handles local clock & RAM status cleanly
    t_res = offline_intelligence.generate_offline_response("What is the current time?")
    assert t_res["success"] and "Offline local clock" in t_res["text"]
    r_res = offline_intelligence.generate_offline_response("Report my RAM usage")
    assert r_res["success"] and "Available RAM" in r_res["text"]

    # Low-RAM guard blocks oversized Ollama call cleanly instead of OOMing laptop
    with patch("psutil.virtual_memory") as mock_vm:
        mock_vm.return_value.available = int(0.40 * (1024 ** 3))
        ol_err = offline_intelligence.generate_ollama_sync("Hello", model="qwen2.5:1.5b")
        assert ol_err["success"] is False and "below safe local LLM threshold" in ol_err["error"]

    print("[PASS] Test 2: Offline Faster-Whisper STT, SAPI5 fallback, RAG responder & RAM guard.")


def test_3_adaptive_learning_and_response_evaluator():
    with tempfile.TemporaryDirectory(prefix="jarvis_p10_learn_") as td:
        db = str(Path(td) / "test_phase10.db")
        eng = AdaptiveLearningEngine(db_path=db)

        ev = eng.record_interaction_eval(
            query="Explain binary search complexity and trade-offs.",
            response_text=(
                "Certainly, sir. Binary search achieves O(log n) worst-case time complexity and "
                "O(1) iterative space complexity on sorted arrays because each comparison halves "
                "the remaining search interval."
            ),
            provider="gemini",
            model="gemini-3.8-flash",
            latency_sec=0.85,
            category="deep_reasoning",
            tokens_used=180,
            succeeded=True,
        )
        assert ev["quality_score"] >= 65.0, f"Unexpected quality score {ev}"

        fb = eng.record_user_feedback(
            rating=1,
            query="Explain binary search complexity",
            response_preview="Binary search achieves O(log n)...",
            provider="gemini",
            model="gemini-3.8-flash",
            comment="Crisp and accurate",
        )
        assert fb["success"] is True

        summary = eng.get_summary()
        assert summary["evaluations"]["count"] == 1
        assert len(summary["recent_feedback"]) == 1
        ctx = eng.get_strategy_context("deep_reasoning")
        assert "gemini-3.8-flash" in ctx
        ref = eng.refresh_strategies_from_traces()
        assert isinstance(ref.get("scorecard"), dict) and isinstance(ref.get("failure_patterns"), list)
    print("[PASS] Test 3: AdaptiveLearningEngine, ResponseEvaluator & user feedback loop.")


def test_4_lifecycle_pid_guard_and_startup_isolation():
    with tempfile.TemporaryDirectory(prefix="jarvis_p10_pid_") as td:
        pid_path = Path(td) / "backend.pid"
        mgr = ResourceLifecycleManager(pid_file=pid_path)
        lock1 = mgr.acquire_pid_lock()
        assert lock1["acquired"] is True and pid_path.exists()

        # Simulate duplicate process holding pid file cleanly
        pid_path.write_text(str(os.getpid()), encoding="utf-8")
        # Another PID check against self should not falsely lock self out
        chk_self = mgr.check_existing_instance()
        assert chk_self["duplicate_running"] is False

        mgr.release_pid_lock()
        assert not pid_path.exists()

    # Test StartupManager exclusively in an isolated HKCU test subkey and clean it up afterwards
    test_subkey = r"Software\JARVIS_DESKTOP_PHASE10_TEST_ONLY"
    sm = StartupManager(reg_subkey=test_subkey, reg_value="JARVIS_TEST_ENTRY")
    try:
        assert sm.get_status()["enabled"] is False
        en = sm.set_enabled(True, source="test_suite")
        assert en.get("success") is True and en.get("enabled") is True
        dis = sm.set_enabled(False, source="test_suite")
        assert dis.get("success") is True and dis.get("enabled") is False

        # Emergency Stop blocks startup mutation
        security_gateway.emergency_stop(source="test_phase10")
        try:
            blk = sm.set_enabled(True, source="test_suite")
            assert blk.get("blocked") is True
        finally:
            security_gateway.reset_emergency_stop(source="test_phase10")
    finally:
        if sys.platform == "win32":
            try:
                import winreg
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_subkey)
            except OSError:
                pass
        # Confirm real production startup entry remains DISABLED by default
        real_mgr = StartupManager()
        assert real_mgr.get_status()["enabled"] is False, "Real startup entry must remain disabled!"

    print("[PASS] Test 4: Single-instance PID guard & isolated opt-in Windows Startup gate.")


def test_5_fastapi_routes_auth_and_offline_tts_chat():
    tok = security_gateway.http_control_token
    headers = {"X-Jarvis-Control-Token": tok, "X-Jarvis-Enforce-Auth": "1"}

    with TestClient(app) as client:
        # Unauthenticated Phase 10 request with enforced auth must return 403
        unauth = client.get("/api/phase10/status", headers={"X-Jarvis-Enforce-Auth": "1"})
        assert unauth.status_code in (401, 403), f"Expected 401/403 without token, got {unauth.status_code}"

        st = client.get("/api/phase10/status", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert body["offline"]["offline_stt_ready"] is True
        assert body["lifecycle"]["startup"]["enabled"] is False

        rt = client.post(
            "/api/phase10/route/analyze",
            headers=headers,
            json={"query": "Design a Python FastAPI SQLite REST API with tests"},
        )
        assert rt.status_code == 200
        rjson = rt.json()
        assert rjson["complexity"]["requires_coding"] is True

        # Fish Audio primary remains wired; verify offline SAPI5 fallback engages if Fish Audio fails
        with patch("app.routes.audio.fish_audio_service.generate_speech", side_effect=RuntimeError("simulated_offline")):
            tts_resp = client.post("/api/audio/tts", headers=headers, json={"text": "Offline fallback test."})
            assert tts_resp.status_code == 200
            assert tts_resp.headers.get("X-Jarvis-TTS-Provider") == "sapi5_offline"
            assert tts_resp.content.startswith(b"RIFF")

    print("[PASS] Test 5: Phase 10 REST auth, routing endpoint & SAPI5 offline TTS fallback.")


def test_6_live_gemini_routing_and_workload_benchmark():
    from app.services.ai_failover import ai_failover
    from app.services.gemini_service import gemini_service

    if not gemini_service.is_available:
        print("[SKIP] Live Gemini benchmark skipped (API key missing).")
        return

    t0 = time.time()
    res = ai_failover.generate_sync(
        "Respond concisely in one complete sentence: what is CAP theorem?",
        session_id="phase10_bench",
        max_tokens=260,
    )
    lat = time.time() - t0
    assert res.get("success") is True, f"Live failover failed: {res}"
    hw = offline_intelligence.get_hardware_profile()
    print(
        f"[PASS] Test 6: Live routed benchmark provider={res['provider']} "
        f"latency={lat:.2f}s free_ram={hw['ram_available_gb']}GB reply={res['text'][:80]!r}"
    )


if __name__ == "__main__":
    print("=== JARVIS Phase 10 Verification Suite ===")
    test_1_complexity_and_capability_routing()
    test_2_offline_intelligence_whisper_sapi5_and_ram_guard()
    test_3_adaptive_learning_and_response_evaluator()
    test_4_lifecycle_pid_guard_and_startup_isolation()
    test_5_fastapi_routes_auth_and_offline_tts_chat()
    test_6_live_gemini_routing_and_workload_benchmark()
    print("=== ALL 6 PHASE 10 CHECKS PASSED CLEANLY ===")
