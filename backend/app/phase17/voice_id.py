"""
Phase 17 Local Offline Personal Voice ID (Speaker Recognition).

Directly adapts OpenUltron's `src/ultron/voice_id.py` (Apache License 2.0):
  - Model: WeSpeaker ResNet34-LM trained on VoxCeleb (CC BY 4.0) via local onnxruntime
  - Features: Kaldi-style 80-band log-mel filterbanks in pure numpy (language-agnostic:
    works seamlessly across English, Telugu, and mixed Telugu-English!)
  - Storage: strictly local under `backend/data/voiceid/` (zero audio/voiceprints sent to cloud!)
  - Optional: when disabled or unenrolled, all speakers pass through
  - Enhanced background / TV noise rejection on top of OpenUltron's active-speech gate:
    minimum RMS energy floor, spectral flatness check, and minimum speech duration
  - OpenUltron #81 short-clip safety: when a pending high-risk action or approval awaits
    confirmation, a short unjudgeable clip is rejected (owner=False, too_short=True)
  - NEVER replaces Phase 5 SecurityGateway, ApprovalStore, or Emergency Stop!
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..config import settings

logger = logging.getLogger("jarvis.phase17.voice_id")

VOICEID_DIR = (Path(settings.DATA_DIR) / "voiceid").resolve()
MODEL_PATH = VOICEID_DIR / "voxceleb_resnet34_LM.onnx"
PRINT_PATH = VOICEID_DIR / "owner.npy"
CONFIG_PATH = VOICEID_DIR / "config.json"

MODEL_URL = (
    "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "/resolve/main/voxceleb_resnet34_LM.onnx"
)
MODEL_SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"

SR = 16000
MIN_SPEECH_SECONDS = 0.8
DEFAULT_THRESHOLD = 0.30
MIN_RMS_ENERGY = 0.008  # Reject faint distant room/TV chatter
MAX_SPECTRAL_FLATNESS = 0.42  # Real speech ~0.04-0.18; broadband noise ~0.55+

# English-only enrollment phrases (Phase 22)
ENROLL_LINES: List[Dict[str, str]] = [
    {"lang": "en", "text": "Hey Jarvis, what is the weather and time today?"},
    {"lang": "en", "text": "Jarvis, open Notepad and save my latest notes."},
    {"lang": "en", "text": "Jarvis, set my speaker volume to sixty percent and open Chrome."},
]

_LEARN_VOICE_RE = re.compile(
    r"\b(?:learn|register|enroll|save|setup|set\s+up|record|retrain|update)\s+(?:my\s+)?voice(?:\s+(?:id|profile|print))?\b"
    r"|నా\s+వాయిస్\s*(?:రిజిస్టర్|సేవ్|నేర్చుకో)",
    re.IGNORECASE,
)
_FORGET_VOICE_RE = re.compile(
    r"\b(?:forget|delete|remove|clear|erase|reset)\s+(?:my\s+)?voice(?:\s+(?:id|profile|print))?\b"
    r"|నా\s+వాయిస్\s*(?:తొలగించు|డిలీట్|మర్చిపో)",
    re.IGNORECASE,
)
_STATUS_VOICE_RE = re.compile(
    r"\b(?:voice\s+id|speaker\s+recognition|voice\s+profile)\s+(?:status|info|enabled|check)\b",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _mel_bank() -> np.ndarray:
    """Kaldi's 80 triangular mel filters over 256 FFT bins (20 Hz to 8 kHz)."""

    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)

    edges = np.linspace(mel(20.0), mel(SR / 2), 82)
    bins = mel(np.arange(256) * SR / 512)
    lo, mid, hi = edges[:-2, None], edges[1:-1, None], edges[2:, None]
    up = (bins - lo) / (mid - lo)
    down = (hi - bins) / (hi - mid)
    return np.maximum(0.0, np.minimum(up, down))  # (80, 256)


def fbank(audio: np.ndarray) -> np.ndarray:
    """(frames, 80) Kaldi-style log-mel features, mean-normalized (from OpenUltron)."""
    x = np.asarray(audio, dtype=np.float64) * 32768.0
    if len(x) < 400:
        raise ValueError("Audio clip too short for filterbank extraction (< 400 samples).")
    n = 1 + (len(x) - 400) // 160
    frames = x[np.arange(400)[None, :] + 160 * np.arange(n)[:, None]]
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1].copy()
    frames[:, 0] *= 0.03
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85
    power = np.abs(np.fft.rfft(frames * window, 512)) ** 2
    feats = np.log(np.maximum(power[:, :256] @ _mel_bank().T, 1.19e-7))
    return (feats - feats.mean(axis=0)).astype(np.float32)


def decode_audio_bytes(raw: bytes, *, fallback_rate: int = SR) -> Tuple[np.ndarray, int]:
    """Decode WAV/FLAC/OGG or raw signed-16 PCM bytes to mono float32 [-1, 1] resampled to 16 kHz."""
    if not raw:
        return np.zeros(0, dtype=np.float32), SR
    audio: Optional[np.ndarray] = None
    sr = fallback_rate
    # Try soundfile first (supports WAV/FLAC/OGG)
    try:
        import soundfile as sf

        data, got_sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = data.mean(axis=1)
        audio = np.asarray(data, dtype=np.float32)
        sr = int(got_sr)
    except Exception:
        # Try stdlib wave
        try:
            with wave.open(io.BytesIO(raw), "rb") as w:
                sr = int(w.getframerate())
                ch = w.getnchannels()
                sw = w.getsampwidth()
                frames = w.readframes(w.getnframes())
            if sw == 2:
                arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            else:
                raise ValueError(f"Unsupported WAV width: {sw}")
            if ch > 1:
                arr = arr.reshape(-1, ch).mean(axis=1)
            audio = arr
        except Exception:
            # Raw 16-bit LE mono PCM
            if len(raw) % 2 == 1:
                raw = raw[:-1]
            audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            sr = fallback_rate

    if audio.size > 0 and sr != SR:
        # Linear resample to 16 kHz (pure numpy, zero librosa needed)
        target_len = max(1, int(round(audio.size * SR / float(sr))))
        idx_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
        idx_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        audio = np.interp(idx_new, idx_old, audio).astype(np.float32)
    return audio, SR


def _speech_quality_metrics(audio: np.ndarray) -> Dict[str, float]:
    """Compute active speech duration, RMS energy, and spectral flatness to reject TV/noise/silence."""
    x = np.asarray(audio, dtype=np.float32)
    if x.size < 320:
        return {"speech_sec": 0.0, "rms": 0.0, "flatness": 1.0, "peak": 0.0}
    frames = x[: (x.size // 320) * 320].reshape(-1, 320)
    frame_rms = np.sqrt((frames.astype(np.float64) ** 2).mean(axis=1))
    peak_rms = float(frame_rms.max()) if frame_rms.size else 0.0
    if peak_rms <= 0.0:
        return {"speech_sec": 0.0, "rms": 0.0, "flatness": 1.0, "peak": 0.0}
    # Active frames above 15% of peak (exact OpenUltron rule) AND above absolute room-noise floor
    active_mask = frame_rms > max(0.15 * peak_rms, MIN_RMS_ENERGY * 0.5)
    speech_sec = float(active_mask.sum() * 0.02)
    active_rms = float(frame_rms[active_mask].mean()) if active_mask.any() else float(frame_rms.mean())

    # Spectral flatness on active frames (tones/voice ~0.01-0.35; static/hiss ~0.75-1.0)
    try:
        act_samples = frames[active_mask].reshape(-1) if active_mask.any() else x
        seg = act_samples[: min(act_samples.size, 16000)]
        mag = np.abs(np.fft.rfft(seg)) + 1e-12
        psd = mag * mag
        geo = float(np.exp(np.mean(np.log(psd))))
        arith = float(np.mean(psd))
        flatness = float(geo / max(arith, 1e-12))
    except Exception:
        flatness = 0.0

    return {
        "speech_sec": round(speech_sec, 3),
        "rms": round(active_rms, 5),
        "flatness": round(flatness, 4),
        "peak": round(float(np.max(np.abs(x))), 4),
    }


class PersonalVoiceID:
    """Thread-safe local offline speaker recognition manager."""

    def __init__(
        self,
        *,
        data_dir: Optional[Path] = None,
        model_path: Optional[Path] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._dir = (data_dir or VOICEID_DIR).resolve()
        self._model_path = (model_path or (self._dir / MODEL_PATH.name)).resolve()
        self._print_path = self._dir / "owner.npy"
        self._config_path = self._dir / "config.json"
        self._session_obj: Any = None
        self._owner_vec: Optional[np.ndarray] = None
        self._enabled: bool = True
        self._threshold: float = DEFAULT_THRESHOLD
        self._sample_count: int = 0
        self._enrolled_at: float = 0.0
        self._languages_enrolled: List[str] = []
        self._last_score: Optional[float] = None
        self._last_decision: Optional[str] = None
        self._load_state()

    def _load_state(self) -> None:
        try:
            if self._config_path.exists():
                cfg = json.loads(self._config_path.read_text(encoding="utf-8"))
                self._enabled = bool(cfg.get("enabled", True))
                self._threshold = float(cfg.get("threshold", DEFAULT_THRESHOLD))
                self._sample_count = int(cfg.get("sample_count", 0))
                self._enrolled_at = float(cfg.get("enrolled_at", 0.0))
                self._languages_enrolled = list(cfg.get("languages", []))
        except Exception as exc:
            logger.debug("Voice ID config load skipped: %s", exc)
        try:
            if self._print_path.exists():
                vec = np.load(str(self._print_path)).astype(np.float32)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    self._owner_vec = vec / norm
        except Exception as exc:
            logger.warning("Could not load voiceprint: %s", exc)
            self._owner_vec = None

    def _save_config(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._config_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "enabled": self._enabled,
                    "threshold": self._threshold,
                    "sample_count": self._sample_count,
                    "enrolled_at": self._enrolled_at,
                    "languages": self._languages_enrolled,
                    "storage": "local_only",
                    "cloud_upload": False,
                    "replaces_security_approvals": False,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, self._config_path)

    def model_verified(self) -> bool:
        """Check local ONNX model exists and matches pinned SHA-256."""
        if not self._model_path.exists():
            return False
        if self._model_path.name == MODEL_PATH.name:
            try:
                digest = hashlib.sha256(self._model_path.read_bytes()).hexdigest()
                return digest == MODEL_SHA256
            except Exception:
                return False
        return self._model_path.stat().st_size > 1000

    def _get_session(self) -> Any:
        with self._lock:
            if self._session_obj is not None:
                return self._session_obj
            if not self._model_path.exists():
                raise RuntimeError(
                    f"Voice ID model not found at {self._model_path}. "
                    "Place voxceleb_resnet34_LM.onnx locally first."
                )
            import onnxruntime as ort

            self._session_obj = ort.InferenceSession(
                str(self._model_path),
                providers=["CPUExecutionProvider"],
            )
            return self._session_obj

    def embed(self, audio: np.ndarray) -> np.ndarray:
        """Compute L2-normalized 256-dim speaker embedding purely locally via ONNX."""
        feats = fbank(audio)[None]
        sess = self._get_session()
        out = sess.run(None, {"feats": feats})[0][0].astype(np.float32)
        norm = float(np.linalg.norm(out))
        if norm <= 0.0:
            raise ValueError("Model returned zero-norm speaker embedding.")
        return out / norm

    def is_enrolled(self) -> bool:
        with self._lock:
            return self._owner_vec is not None and self._print_path.exists()

    def is_active(self) -> bool:
        with self._lock:
            return self._enabled and self._owner_vec is not None and self._model_path.exists()

    def set_enabled(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            self._enabled = bool(enabled)
            self._save_config()
        return self.get_status()

    def set_threshold(self, threshold: float) -> Dict[str, Any]:
        val = max(0.15, min(0.80, float(threshold)))
        with self._lock:
            self._threshold = round(val, 3)
            self._save_config()
        return self.get_status()

    def enroll(
        self,
        clips: List[np.ndarray],
        *,
        languages: Optional[List[str]] = None,
        mode: str = "replace",
    ) -> Dict[str, Any]:
        """
        Register or retrain the owner's local voiceprint from 1+ speech clips (3+ recommended).
        mode='replace' replaces existing profile; mode='blend' blends new clips with existing.
        """
        valid_embs: List[np.ndarray] = []
        rejected: List[Dict[str, Any]] = []
        for idx, clip in enumerate(clips):
            m = _speech_quality_metrics(clip)
            if m["speech_sec"] < MIN_SPEECH_SECONDS:
                rejected.append({"clip": idx, "reason": "too_short", **m})
                continue
            if m["rms"] < MIN_RMS_ENERGY:
                rejected.append({"clip": idx, "reason": "too_quiet", **m})
                continue
            if m["flatness"] > MAX_SPECTRAL_FLATNESS:
                rejected.append({"clip": idx, "reason": "noise_like", **m})
                continue
            valid_embs.append(self.embed(clip))

        if not valid_embs:
            return {
                "success": False,
                "enrolled": self.is_enrolled(),
                "error": "No valid speech clips met quality threshold (need >=0.8s clear speech).",
                "rejected": rejected,
            }

        with self._lock:
            if mode == "blend" and self._owner_vec is not None:
                all_embs = [self._owner_vec] + valid_embs
                mean = np.mean(all_embs, axis=0).astype(np.float32)
                self._sample_count += len(valid_embs)
                langs = sorted(set(self._languages_enrolled + (languages or ["auto"])))
            else:
                mean = np.mean(valid_embs, axis=0).astype(np.float32)
                self._sample_count = len(valid_embs)
                langs = sorted(set(languages or ["auto"]))

            vec = mean / (float(np.linalg.norm(mean)) or 1.0)
            self._dir.mkdir(parents=True, exist_ok=True)
            tmp_npy = self._print_path.with_suffix(".tmp.npy")
            np.save(str(tmp_npy), vec)
            os.replace(tmp_npy, self._print_path)
            self._owner_vec = vec
            self._enrolled_at = time.time()
            self._languages_enrolled = langs
            self._enabled = True
            self._save_config()

        logger.info(
            "[PHASE17:VOICEID] Saved local owner voiceprint (%s): samples=%d rejected=%d langs=%s",
            mode, self._sample_count, len(rejected), self._languages_enrolled,
        )
        return {
            "success": True,
            "enrolled": True,
            "mode": mode,
            "accepted_clips": len(valid_embs),
            "rejected": rejected,
            "status": self.get_status(),
        }

    def forget(self) -> Dict[str, Any]:
        """Remove local owner voiceprint completely."""
        with self._lock:
            had = self._print_path.exists()
            self._print_path.unlink(missing_ok=True)
            self._owner_vec = None
            self._sample_count = 0
            self._enrolled_at = 0.0
            self._languages_enrolled = []
            self._last_score = None
            self._last_decision = None
            self._save_config()
        logger.info("[PHASE17:VOICEID] Local voiceprint removed (had_profile=%s).", had)
        return {"success": True, "removed": had, "enrolled": False, "status": self.get_status()}

    def verify(
        self,
        audio: np.ndarray,
        *,
        pending_approval: bool = False,
    ) -> Dict[str, Any]:
        """
        Verify whether an audio clip matches the registered owner.
        Returns honest telemetry including noise/TV rejection reasons.
        SECURITY NOTE: NEVER bypasses SecurityGateway / ApprovalStore / Emergency Stop.
        """
        if not self.is_active():
            return {
                "owner": True,
                "checked": False,
                "active": False,
                "score": None,
                "threshold": self._threshold,
                "reason": "voice_id_inactive_or_unenrolled",
                "replaces_security_approvals": False,
            }

        metrics = _speech_quality_metrics(audio)
        if audio.size == 0:
            return {
                "owner": False,
                "checked": True,
                "active": True,
                "score": None,
                "threshold": self._threshold,
                "reason": "empty_audio",
                "metrics": metrics,
                "replaces_security_approvals": False,
            }

        # Reject silent / ultra-faint distant TV / broadband noise bursts
        if metrics["rms"] < MIN_RMS_ENERGY:
            self._last_decision = "rejected_background_quiet"
            return {
                "owner": False,
                "checked": True,
                "active": True,
                "score": None,
                "threshold": self._threshold,
                "reason": "background_too_quiet",
                "metrics": metrics,
                "replaces_security_approvals": False,
            }
        if metrics["flatness"] > MAX_SPECTRAL_FLATNESS:
            self._last_decision = "rejected_noise"
            return {
                "owner": False,
                "checked": True,
                "active": True,
                "score": None,
                "threshold": self._threshold,
                "reason": "non_speech_noise_detected",
                "metrics": metrics,
                "replaces_security_approvals": False,
            }

        # Short-clip rule (OpenUltron #81): normal short "yes/stop" passes unless pending approval awaits!
        if metrics["speech_sec"] < MIN_SPEECH_SECONDS:
            if pending_approval:
                self._last_decision = "rejected_short_pending_approval"
                return {
                    "owner": False,
                    "checked": True,
                    "active": True,
                    "score": None,
                    "too_short": True,
                    "threshold": self._threshold,
                    "reason": "clip_too_short_for_pending_approval",
                    "metrics": metrics,
                    "replaces_security_approvals": False,
                }
            return {
                "owner": True,
                "checked": False,
                "active": True,
                "score": None,
                "too_short": True,
                "threshold": self._threshold,
                "reason": "clip_too_short_passthrough",
                "metrics": metrics,
                "replaces_security_approvals": False,
            }

        try:
            emb = self.embed(audio)
            with self._lock:
                owner = self._owner_vec
                thr = self._threshold
            sim = float(emb @ owner)
            sim_r = round(sim, 4)
            is_match = sim >= thr
            self._last_score = sim_r
            self._last_decision = "accepted_owner" if is_match else "rejected_speaker"
            logger.info("[PHASE17:VOICEID] score=%.3f threshold=%.2f -> %s", sim, thr, self._last_decision)
            return {
                "owner": is_match,
                "checked": True,
                "active": True,
                "score": sim_r,
                "threshold": thr,
                "reason": self._last_decision,
                "metrics": metrics,
                "replaces_security_approvals": False,
            }
        except Exception as exc:
            # Fail open on broken local ONNX inference only for wake filter (never security approvals)
            logger.warning("[PHASE17:VOICEID] Verification error (not blocking wake): %s", exc)
            return {
                "owner": not pending_approval,
                "checked": False,
                "active": True,
                "score": None,
                "error": str(exc),
                "threshold": self._threshold,
                "reason": "inference_error",
                "replaces_security_approvals": False,
            }

    @staticmethod
    def detect_voiceid_command(prompt: str) -> Optional[str]:
        raw = (prompt or "").strip()
        if not raw or len(raw) > 100:
            return None
        if _FORGET_VOICE_RE.search(raw):
            return "forget"
        if _LEARN_VOICE_RE.search(raw):
            return "enroll"
        if _STATUS_VOICE_RE.search(raw):
            return "status"
        return None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "enrolled": self._owner_vec is not None and self._print_path.exists(),
                "active": self._enabled and self._owner_vec is not None and self._model_path.exists(),
                "model_present": self._model_path.exists(),
                "model_path": str(self._model_path),
                "model_name": "wespeaker/voxceleb_resnet34_LM (CC BY 4.0)",
                "voiceprint_path": str(self._print_path),
                "storage": "local_only",
                "cloud_upload": False,
                "offline_ready": self._model_path.exists(),
                "threshold": self._threshold,
                "sample_count": self._sample_count,
                "enrolled_at": self._enrolled_at,
                "languages_enrolled": list(self._languages_enrolled),
                "supported_languages": ["en", "te", "en-te"],
                "enroll_lines": ENROLL_LINES,
                "last_score": self._last_score,
                "last_decision": self._last_decision,
                "replaces_security_approvals": False,
            }


personal_voice_id = PersonalVoiceID()
