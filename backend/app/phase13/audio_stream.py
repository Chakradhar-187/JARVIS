"""
Phase 13 Real-Time Streaming Audio Engine & EarlyTranscriber + Bluetooth Audio Inspector.

Adapted in pure Python from Freefall's streaming PCM ring buffer and `EarlyTranscriber`
(`pause_ms=250`) architecture (Copyright (c) 2026 Freefall contributors, MIT License).
- Ring buffer strictly capped at 30s of 16 kHz mono Int16 PCM (~960 KB/session).
- Adaptive RMS VAD triggers early partial transcripts during natural speech pauses (>= 250ms)
  and automatic utterance completion on sustained silence (>= 750ms, or 1300ms if mid-clause).
- Read-only Bluetooth HFP vs A2DP compatibility check (never alters Windows audio settings).
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import threading
import time
import uuid
import wave
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

from ..services.speech_service import speech_service
from .speculative_planner import SpeculativePlan, is_utterance_syntactically_complete, speculative_planner

logger = logging.getLogger("jarvis.phase13.audio_stream")

TARGET_SR = 16000
MAX_BUFFER_SECONDS = 30
MAX_BUFFER_SAMPLES = TARGET_SR * MAX_BUFFER_SECONDS  # 480,000 int16 samples = 960 KB


def get_audio_profile_status() -> Dict[str, Any]:
    """
    Read-only inspection of Windows audio devices via `sounddevice`.
    Detects Bluetooth HFP (Hands-Free 8kHz/16kHz mono) vs A2DP Stereo (44.1/48kHz).
    Never modifies OS audio endpoints or profile settings.
    """
    info: Dict[str, Any] = {
        "default_input": None,
        "default_output": None,
        "bluetooth_hfp_endpoints_present": [],
        "active_output_is_bluetooth_hfp": False,
        "active_input_is_bluetooth_hfp": False,
        "simultaneous_a2dp_and_bt_mic_supported": True,
        "recommended_mode": "full_duplex_a2dp_safe",
        "warning": None,
        "os_settings_modified": False,
    }
    try:
        import sounddevice as sd

        devs = sd.query_devices()
        def_in, def_out = sd.default.device
        if isinstance(def_in, int) and 0 <= def_in < len(devs):
            d_in = devs[def_in]
            info["default_input"] = {
                "index": def_in,
                "name": str(d_in.get("name", "")),
                "channels": int(d_in.get("max_input_channels", 0)),
                "sample_rate": float(d_in.get("default_samplerate", 0)),
            }
            low_in = str(d_in.get("name", "")).lower()
            if "hands-free" in low_in or "bthhfenum" in low_in:
                info["active_input_is_bluetooth_hfp"] = True
        if isinstance(def_out, int) and 0 <= def_out < len(devs):
            d_out = devs[def_out]
            info["default_output"] = {
                "index": def_out,
                "name": str(d_out.get("name", "")),
                "channels": int(d_out.get("max_output_channels", 0)),
                "sample_rate": float(d_out.get("default_samplerate", 0)),
            }
            low_out = str(d_out.get("name", "")).lower()
            if "hands-free" in low_out or "bthhfenum" in low_out:
                info["active_output_is_bluetooth_hfp"] = True

        seen_bt: set[str] = set()
        for d in devs:
            nm = str(d.get("name", ""))
            low = nm.lower()
            if "hands-free" in low or "bthhfenum" in low:
                clean = nm.replace("\r", " ").replace("\n", " ").strip()
                if "(" in clean and clean.endswith(")"):
                    alias = clean.split(";")[-1].strip("() ")
                else:
                    alias = clean
                if alias and alias not in seen_bt:
                    seen_bt.add(alias)
                    info["bluetooth_hfp_endpoints_present"].append(alias)

        if info["active_output_is_bluetooth_hfp"] or info["active_input_is_bluetooth_hfp"]:
            info["simultaneous_a2dp_and_bt_mic_supported"] = False
            info["recommended_mode"] = "half_duplex_tts_mic_release"
            info["warning"] = (
                "Bluetooth Hands-Free (HFP) endpoint is active. Windows cannot run high-quality "
                "A2DP stereo playback and Bluetooth mic capture simultaneously on the same headset; "
                "JARVIS automatically pauses mic capture during TTS replies (press Escape or Space to interrupt)."
            )
        elif info["bluetooth_hfp_endpoints_present"]:
            info["simultaneous_a2dp_and_bt_mic_supported"] = True
            info["recommended_mode"] = "a2dp_with_laptop_mic_or_half_duplex_release"
            info["warning"] = (
                "Bluetooth headsets detected on this PC. Keeping output on A2DP Stereo/Speakers while "
                "releasing mic tracks during TTS preserves clarity without altering Windows audio settings."
            )
    except Exception as exc:
        info["error"] = str(exc)
    return info


def pcm16_to_wav_bytes(pcm_int16: np.ndarray, sample_rate: int = TARGET_SR) -> bytes:
    """Encode a 1D int16 numpy PCM array into an in-memory WAV container (<0.5ms)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm_int16.astype(np.int16, copy=False).tobytes())
    return buf.getvalue()


def _resample_to_16k(pcm: np.ndarray, src_sr: int) -> np.ndarray:
    if src_sr == TARGET_SR or len(pcm) == 0:
        return pcm.astype(np.int16, copy=False)
    dst_len = max(1, int(round(len(pcm) * TARGET_SR / float(src_sr))))
    x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    resampled = np.interp(x_new, x_old, pcm.astype(np.float32))
    return np.clip(resampled, -32768, 32767).astype(np.int16)


@dataclass
class AudioStreamSession:
    session_id: str
    utterance_id: str = field(default_factory=lambda: f"utt_{uuid.uuid4().hex[:10]}")
    language: str = "auto"
    mode: str = "ptt"  # ptt | wake | stream
    sample_rate: int = TARGET_SR
    pause_ms: int = 250
    utterance_end_ms: int = 750
    incomplete_end_ms: int = 1300
    min_speech_ms: int = 200
    created_at: float = field(default_factory=time.time)
    last_chunk_at: float = field(default_factory=time.time)
    # Ring buffer of Int16 PCM at 16 kHz (strictly capped at 960 KB)
    _pcm: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int16))
    _noise_floor: float = 0.004
    speech_detected: bool = False
    voiced_ms: float = 0.0
    voiced_samples: int = 0
    last_partial_voiced_samples: int = 0
    silence_ms: float = 0.0
    last_partial_samples: int = 0
    last_partial_text: str = ""
    last_partial_lang: str = "en"
    last_partial_provider: str = ""
    last_partial_plan: Optional[SpeculativePlan] = None
    revision: int = 0
    finalized: bool = False
    stt_in_flight: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reset_utterance(self, *, utterance_id: Optional[str] = None, language: Optional[str] = None, mode: Optional[str] = None) -> None:
        with self.lock:
            self.utterance_id = utterance_id or f"utt_{uuid.uuid4().hex[:10]}"
            if language:
                self.language = language
            if mode:
                self.mode = mode
            self._pcm = np.zeros(0, dtype=np.int16)
            self.speech_detected = False
            self.voiced_ms = 0.0
            self.voiced_samples = 0
            self.last_partial_voiced_samples = 0
            self.silence_ms = 0.0
            self.last_partial_samples = 0
            self.last_partial_text = ""
            self.last_partial_lang = "en"
            self.last_partial_provider = ""
            self.last_partial_plan = None
            self.revision = 0
            self.finalized = False
            self.last_chunk_at = time.time()

    def append_pcm16(self, raw_pcm_bytes: bytes, *, sample_rate: int = TARGET_SR) -> Dict[str, Any]:
        if not raw_pcm_bytes:
            return {"accepted": False, "reason": "empty"}
        if len(raw_pcm_bytes) % 2 != 0:
            raw_pcm_bytes = raw_pcm_bytes[:-1]
        arr = np.frombuffer(raw_pcm_bytes, dtype=np.int16)
        if sample_rate != TARGET_SR:
            arr = _resample_to_16k(arr, sample_rate)
        if len(arr) == 0:
            return {"accepted": False, "reason": "empty"}

        chunk_ms = (len(arr) / float(TARGET_SR)) * 1000.0
        rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))

        with self.lock:
            if self.finalized:
                return {"accepted": False, "reason": "already_finalized"}
            self.last_chunk_at = time.time()
            # Adaptive noise floor tracking (only drifts slowly downward / during non-speech)
            thresh = max(0.012, self._noise_floor * 2.8)
            is_voiced = rms >= thresh
            if not is_voiced:
                self._noise_floor = min(0.025, 0.92 * self._noise_floor + 0.08 * rms)
                if self.speech_detected:
                    self.silence_ms += chunk_ms
            else:
                self.speech_detected = True
                self.voiced_ms += chunk_ms
                self.voiced_samples += len(arr)
                self.silence_ms = 0.0

            combined = np.concatenate([self._pcm, arr])
            if len(combined) > MAX_BUFFER_SAMPLES:
                combined = combined[-MAX_BUFFER_SAMPLES:]
            self._pcm = combined

            # Only re-trigger EarlyTranscriber when NEW voiced speech arrived (prevents redundant
            # API calls during trailing silence pauses!).
            new_voiced_since_partial = self.voiced_samples - self.last_partial_voiced_samples
            should_early_transcribe = (
                self.speech_detected
                and self.voiced_ms >= self.min_speech_ms
                and self.silence_ms >= self.pause_ms
                and new_voiced_since_partial >= int(TARGET_SR * 0.15)
                and not self.stt_in_flight
            )
            eff_end_ms = self.utterance_end_ms
            if self.last_partial_text and not is_utterance_syntactically_complete(self.last_partial_text):
                eff_end_ms = self.incomplete_end_ms
            should_auto_finalize = (
                self.speech_detected
                and self.voiced_ms >= self.min_speech_ms
                and self.silence_ms >= eff_end_ms
            ) or (len(self._pcm) >= MAX_BUFFER_SAMPLES)

            return {
                "accepted": True,
                "rms": round(rms, 5),
                "threshold": round(thresh, 5),
                "is_voiced": is_voiced,
                "voiced_ms": round(self.voiced_ms, 1),
                "silence_ms": round(self.silence_ms, 1),
                "buffer_ms": round((len(self._pcm) / float(TARGET_SR)) * 1000.0, 1),
                "buffer_bytes": int(self._pcm.nbytes),
                "should_early_transcribe": should_early_transcribe,
                "should_auto_finalize": should_auto_finalize,
            }

    def snapshot_wav(self) -> tuple[bytes, int]:
        with self.lock:
            snap = self._pcm.copy()
        if len(snap) == 0:
            return b"", 0
        return pcm16_to_wav_bytes(snap, TARGET_SR), len(snap)


class StreamingAudioManager:
    """Manages per-WebSocket streaming audio sessions + Freefall-style EarlyTranscriber."""

    def __init__(self) -> None:
        self._sessions: Dict[str, AudioStreamSession] = {}
        self._lock = threading.Lock()
        self.total_chunks = 0
        self.total_early_transcripts = 0
        self.total_auto_finalizations = 0

    def get_or_create(self, session_id: str) -> AudioStreamSession:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                sess = AudioStreamSession(session_id=session_id)
                self._sessions[session_id] = sess
            return sess

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def start_utterance(
        self,
        session_id: str,
        *,
        utterance_id: Optional[str] = None,
        language: str = "auto",
        mode: str = "ptt",
    ) -> AudioStreamSession:
        sess = self.get_or_create(session_id)
        sess.reset_utterance(utterance_id=utterance_id, language=language, mode=mode)
        return sess

    async def process_chunk(
        self,
        session_id: str,
        *,
        pcm16_bytes: Optional[bytes] = None,
        container_bytes: Optional[bytes] = None,
        mime_type: str = "audio/webm",
        sample_rate: int = TARGET_SR,
        language: Optional[str] = None,
        is_busy: bool = False,
    ) -> Dict[str, Any]:
        """
        Ingest one audio chunk into the ring buffer, trigger EarlyTranscriber on natural pauses
        (>= 250ms), run read-only SpeculativePlanner, and flag automatic utterance completion.
        """
        sess = self.get_or_create(session_id)
        if language:
            sess.language = language

        if pcm16_bytes is None and container_bytes:
            # Decode WebM/WAV/OGG/MP3 container bytes to 16kHz mono float32 -> int16 via offline helper
            try:
                from ..phase10.offline import offline_intelligence

                f32 = await asyncio.to_thread(offline_intelligence._decode_audio_to_float32_16k, container_bytes)
                if len(f32) > 0:
                    pcm16_bytes = np.clip(f32 * 32767.0, -32768, 32767).astype(np.int16).tobytes()
                    sample_rate = TARGET_SR
            except Exception as exc:
                return {"accepted": False, "error": f"Audio chunk decode failed: {exc}"}

        vad = sess.append_pcm16(pcm16_bytes or b"", sample_rate=sample_rate)
        if not vad.get("accepted"):
            return vad
        self.total_chunks += 1

        partial_event: Optional[Dict[str, Any]] = None
        if vad.get("should_early_transcribe"):
            partial_event = await self.run_early_transcribe(sess, is_busy=is_busy)

        return {
            **vad,
            "utterance_id": sess.utterance_id,
            "partial": partial_event,
            "auto_finalize": bool(vad.get("should_auto_finalize")),
        }

    async def run_early_transcribe(self, sess: AudioStreamSession, *, is_busy: bool = False) -> Optional[Dict[str, Any]]:
        """Transcribe current utterance snapshot during a speech pause & run read-only speculative planner."""
        with sess.lock:
            if sess.stt_in_flight or sess.finalized:
                return None
            sess.stt_in_flight = True
        try:
            wav_bytes, n_samples = sess.snapshot_wav()
            if not wav_bytes or n_samples < int(TARGET_SR * 0.18):
                return None
            t0 = time.perf_counter()
            res = await speech_service.transcribe_audio(
                wav_bytes,
                mime_type="audio/wav",
                language=sess.language,
                prefer_fast_stt=True,
            )
            lat_ms = (time.perf_counter() - t0) * 1000.0
            txt = str(res.get("text") or "").strip()
            lang = str(res.get("language") or "en")
            prov = str(res.get("provider") or "")
            with sess.lock:
                sess.last_partial_samples = n_samples
                sess.last_partial_voiced_samples = sess.voiced_samples
                if txt:
                    sess.last_partial_text = txt
                    sess.last_partial_lang = lang
                    sess.last_partial_provider = prov
                    sess.revision += 1
                    rev = sess.revision
                else:
                    rev = sess.revision
            if not txt:
                return None
            self.total_early_transcripts += 1
            speculative_planner.metrics.record_partial(lat_ms)
            plan = await asyncio.to_thread(
                speculative_planner.plan,
                txt,
                utterance_id=sess.utterance_id,
                revision=rev,
                is_final=False,
                is_busy=is_busy,
                warm_read_only=True,
            )
            with sess.lock:
                sess.last_partial_plan = plan
            return {
                "utterance_id": sess.utterance_id,
                "revision": rev,
                "text": txt,
                "language": lang,
                "provider": prov,
                "latency_ms": round(lat_ms, 1),
                "early_pause": True,
                "speculative_plan": plan.to_public_dict(),
            }
        except Exception as exc:
            logger.debug("EarlyTranscriber partial error: %s", exc)
            return None
        finally:
            with sess.lock:
                sess.stt_in_flight = False

    async def finalize_utterance(
        self,
        session_id: str,
        *,
        is_busy: bool = False,
        override_text: Optional[str] = None,
        auto_finalized: bool = False,
    ) -> Dict[str, Any]:
        """Finalize the current utterance cleanly, reusing early transcript when audio hasn't grown."""
        sess = self.get_or_create(session_id)
        with sess.lock:
            if sess.finalized:
                return {"success": False, "already_finalized": True, "utterance_id": sess.utterance_id}
            sess.finalized = True
            utt_id = sess.utterance_id
            prev_text = sess.last_partial_text
            prev_voiced = sess.last_partial_voiced_samples
            prev_lang = sess.last_partial_lang
            prev_prov = sess.last_partial_provider
            cur_samples = len(sess._pcm)
            cur_voiced = sess.voiced_samples
            lang_pref = sess.language
        if auto_finalized:
            self.total_auto_finalizations += 1

        if override_text and override_text.strip():
            txt = override_text.strip()
            lang = speech_service.detect_language(txt)
            prov = "client_override"
            stt_ms = 0.0
            reused = False
        elif prev_text and (cur_voiced - prev_voiced) < int(TARGET_SR * 0.15):
            # Reuse EarlyTranscriber result directly -> ZERO extra STT API call on silence tail!
            txt = prev_text
            lang = prev_lang
            prov = f"{prev_prov}:early_reuse"
            stt_ms = 0.0
            reused = True
            with speculative_planner.metrics._lock:
                speculative_planner.metrics.api_calls_saved += 1
        else:
            wav_bytes, _ = sess.snapshot_wav()
            if not wav_bytes or cur_samples < int(TARGET_SR * 0.15):
                return {"success": False, "text": "", "utterance_id": utt_id, "error": "Utterance too short."}
            t0 = time.perf_counter()
            res = await speech_service.transcribe_audio(
                wav_bytes,
                mime_type="audio/wav",
                language=lang_pref,
                prefer_fast_stt=True,
            )
            stt_ms = (time.perf_counter() - t0) * 1000.0
            txt = str(res.get("text") or "").strip()
            lang = str(res.get("language") or "en")
            prov = str(res.get("provider") or "")
            reused = False

        if not txt:
            return {"success": False, "text": "", "utterance_id": utt_id, "stt_ms": round(stt_ms, 1)}

        plan = speculative_planner.plan(
            txt,
            utterance_id=utt_id,
            revision=sess.revision + 1,
            is_final=True,
            is_busy=is_busy,
            warm_read_only=False,
        )
        return {
            "success": True,
            "utterance_id": utt_id,
            "text": txt,
            "language": lang,
            "provider": prov,
            "stt_ms": round(stt_ms, 1),
            "reused_early_transcript": reused,
            "auto_finalized": auto_finalized,
            "speculative_plan": plan.to_public_dict(),
        }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            active_sessions = len(self._sessions)
            buf_kb = round(sum(len(s._pcm) * 2 for s in self._sessions.values()) / 1024.0, 1)
        return {
            "active_sessions": active_sessions,
            "buffer_ram_kb": buf_kb,
            "max_buffer_per_session_kb": round((MAX_BUFFER_SAMPLES * 2) / 1024.0, 1),
            "total_chunks": self.total_chunks,
            "total_early_transcripts": self.total_early_transcripts,
            "total_auto_finalizations": self.total_auto_finalizations,
            "audio_profile": get_audio_profile_status(),
            "latency_metrics": speculative_planner.metrics.snapshot(),
            "prevented_duplicates": speculative_planner.dedup.prevented_duplicates,
        }


streaming_audio_manager = StreamingAudioManager()
