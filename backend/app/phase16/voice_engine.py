"""
Phase 16 Unified Dual-Identity Voice Engine.

Consistent voice-selection contract (zero accidental male/female flips or duplicates):
  1. JARVIS online  + purpose='intro'    -> Windows SAPI5 'Microsoft David Desktop' (existing male voice)
  2. JARVIS online  + purpose='response' -> Fish Audio configured voice ('Sarah', female)
     (transient Fish failure online falls back to same-gender SAPI5 'Microsoft Zira Desktop', never male David!)
  3. JARVIS offline + any purpose        -> Windows SAPI5 'Microsoft David Desktop' (existing male offline voice)
  4. ULTRON online  + any purpose        -> OpenUltron original Edge TTS configuration:
       en-US-ChristopherNeural (male), te-IN-MohanNeural (Telugu male), hi-IN-MadhurNeural (Hindi male),
       rate='-6%', pitch='-12Hz' + metallic fx() DSP (Apache-2.0 OpenUltron adaptation).
  5. ULTRON offline + any purpose        -> Windows SAPI5 'Microsoft David Desktop' + same metallic fx() DSP.

Voice DSP & Edge TTS configuration adapted from OpenUltron
(https://github.com/codeWithNitish01/OpenUltron, `src/ultron/ultron_voice.py`, Apache License 2.0).
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import soundfile as sf

from ..config import settings
from .connectivity import connectivity_monitor
from .identity import IDENTITY_JARVIS, IDENTITY_ULTRON, identity_manager, normalize_identity

logger = logging.getLogger("jarvis.phase16.voice")

# OpenUltron exact Edge TTS defaults (from src/ultron/ultron_voice.py, Apache-2.0)
ULTRON_EDGE_VOICE_EN = "en-US-ChristopherNeural"
ULTRON_EDGE_VOICE_HI = "hi-IN-MadhurNeural"
ULTRON_EDGE_VOICE_TE = "te-IN-MohanNeural"
ULTRON_EDGE_RATE = "-6%"
ULTRON_EDGE_PITCH = "-12Hz"
ULTRON_FX_AMOUNT = 1.0

_DEDUP_WINDOW_SEC = 2.5
_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_SAPI_LOCK = threading.Lock()


def _clean_tts_text(text: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", " ", text or "")
    cleaned = re.sub(r"[`*#_~]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def pick_ultron_edge_voice(text: str = "") -> str:
    """Phase 22 English-only ULTRON neural voice (preserves OpenUltron en-US-ChristopherNeural)."""
    return ULTRON_EDGE_VOICE_EN


def apply_ultron_fx(audio: np.ndarray, sr: int, amount: float = ULTRON_FX_AMOUNT) -> np.ndarray:
    """
    OpenUltron metallic robotic DSP chain (pure numpy + scipy.signal, Apache-2.0):
      - ~118 Hz comb filter (delay 8.5 ms, feedback -0.5)
      - 21 ms delayed doubling (0.28 mix)
      - 2nd-order 260 Hz Butterworth low-pass bass weight (0.55 mix)
      - Faint 46 Hz ring modulation (0.12 mix)
      - Peak normalized to 0.9
    """
    if amount <= 0.0 or audio.size == 0 or sr <= 0:
        return audio.astype(np.float32, copy=False)
    x = audio.astype(np.float32, copy=False)
    if x.ndim > 1:
        x = x.mean(axis=1)
    try:
        from scipy.signal import butter, lfilter

        # 1. Comb resonance (~118 Hz metallic shell)
        d = max(1, int(sr * 0.0085))
        a = np.zeros(d + 1, dtype=np.float32)
        a[0] = 1.0
        a[d] = 0.5
        comb = lfilter([1.0], a, x).astype(np.float32)

        # 2. 21 ms doubling
        late_n = max(1, int(sr * 0.021))
        late = np.zeros_like(comb)
        if late_n < comb.size:
            late[late_n:] = comb[:-late_n]
        y = comb + 0.28 * late

        # 3. 260 Hz bass weight
        nyq = sr * 0.5
        cutoff = min(0.95, 260.0 / nyq)
        b_lp, a_lp = butter(2, cutoff, btype="low")
        low = lfilter(b_lp, a_lp, x).astype(np.float32)
        y = y + 0.55 * low

        # 4. 46 Hz ring modulation sheen
        t = np.arange(y.size, dtype=np.float32) / float(sr)
        ring = y * np.sin(2.0 * np.pi * 46.0 * t).astype(np.float32)
        y = y + 0.12 * ring

        out = (1.0 - float(amount)) * x + float(amount) * y
        peak = float(np.max(np.abs(out))) or 1.0
        return np.clip(out * (0.9 / peak), -1.0, 1.0).astype(np.float32)
    except Exception as exc:
        logger.warning("[PHASE16] Ultron FX DSP failed, returning clean audio: %s", exc)
        return np.clip(x, -1.0, 1.0).astype(np.float32)


def _encode_wav_bytes(samples: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _sapi5_synthesize_wav(text: str, *, gender_pref: str = "male", rate: int = 178) -> Tuple[bytes, str]:
    """Thread-safe Windows SAPI5 synthesis returning (wav_bytes, actual_voice_name)."""
    clean = _clean_tts_text(text)
    if not clean:
        return b"", ""
    import pyttsx3

    tmp_dir = Path(settings.DATA_DIR) / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_path = tmp_dir / f"p16_sapi5_{uuid.uuid4().hex[:10]}.wav"
    chosen_name = "default"
    with _SAPI_LOCK:
        try:
            engine = pyttsx3.init()
            try:
                engine.setProperty("rate", rate)
                voices = engine.getProperty("voices") or []
                target_keys = ("zira", "hazel", "susan", "female") if gender_pref == "female" else ("david", "mark", "george", "male")
                for v in voices:
                    vname = str(getattr(v, "name", ""))
                    if any(k in vname.lower() for k in target_keys):
                        engine.setProperty("voice", v.id)
                        chosen_name = vname
                        break
                else:
                    if voices:
                        engine.setProperty("voice", voices[0].id)
                        chosen_name = str(getattr(voices[0], "name", "default"))
            except Exception:
                pass
            engine.save_to_file(clean, str(out_path))
            engine.runAndWait()
            try:
                engine.stop()
            except Exception:
                pass
            if out_path.exists() and out_path.stat().st_size > 44:
                return out_path.read_bytes(), chosen_name
            return b"", chosen_name
        finally:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass


def _apply_fx_to_audio_bytes(raw_bytes: bytes, *, fx_amount: float = ULTRON_FX_AMOUNT) -> bytes:
    """Decode WAV or MP3 bytes via soundfile, apply OpenUltron metallic FX, return 16-bit WAV bytes."""
    data, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32")
    processed = apply_ultron_fx(data, int(sr), amount=fx_amount)
    return _encode_wav_bytes(processed, int(sr))


@dataclass
class VoiceSynthesisResult:
    audio_bytes: bytes
    media_type: str
    fmt: str
    provider: str
    voice: str
    identity: str
    purpose: str
    online: bool
    gender: str
    fx_applied: bool
    deduped: bool
    latency_ms: float

    def headers(self) -> Dict[str, str]:
        return {
            "X-Jarvis-TTS-Provider": self.provider,
            "X-Jarvis-Voice-Name": self.voice,
            "X-Jarvis-Identity": self.identity,
            "X-Jarvis-TTS-Purpose": self.purpose,
            "X-Jarvis-Internet-Online": "true" if self.online else "false",
            "X-Jarvis-TTS-Gender": self.gender,
            "X-Jarvis-TTS-FX": "true" if self.fx_applied else "false",
            "X-Jarvis-TTS-Deduped": "true" if self.deduped else "false",
        }


class DualVoiceEngine:
    """Single source of truth for JARVIS and ULTRON TTS routing, FX, and deduplication."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._dedup_cache: Dict[Tuple[str, str, bool, str], Tuple[float, VoiceSynthesisResult]] = {}
        self._last_telemetry: Optional[Dict[str, Any]] = None

    def get_routing_matrix(self) -> Dict[str, Any]:
        return {
            "provider_attribution": {
                "jarvis_online_response": "Fish Audio (configured personal voice)",
                "jarvis_online_intro": "Windows SAPI5 (Microsoft David Desktop)",
                "jarvis_offline": "Windows SAPI5 (Microsoft David Desktop)",
                "ultron_online": f"Microsoft Edge TTS ({ULTRON_EDGE_VOICE_EN} / {ULTRON_EDGE_VOICE_TE} / {ULTRON_EDGE_VOICE_HI}, rate={ULTRON_EDGE_RATE}, pitch={ULTRON_EDGE_PITCH}) + OpenUltron metallic FX DSP (Apache-2.0)",
                "ultron_offline": "Windows SAPI5 (Microsoft David Desktop) + OpenUltron metallic FX DSP (Apache-2.0)",
            },
            "rules": [
                {"identity": "jarvis", "online": True, "purpose": "intro", "provider": "sapi5_jarvis_intro_male", "voice": "Microsoft David Desktop", "gender": "male", "fx": False},
                {"identity": "jarvis", "online": True, "purpose": "response", "provider": "fish_audio_jarvis_female", "voice": "Sarah (FISH_VOICE_ID)", "gender": "female", "fx": False},
                {"identity": "jarvis", "online": False, "purpose": "intro|response", "provider": "sapi5_jarvis_offline_male", "voice": "Microsoft David Desktop", "gender": "male", "fx": False},
                {"identity": "ultron", "online": True, "purpose": "intro|response", "provider": "edge_ultron_male_fx", "voice": ULTRON_EDGE_VOICE_EN, "gender": "male", "fx": True},
                {"identity": "ultron", "online": False, "purpose": "intro|response", "provider": "sapi5_ultron_offline_fx", "voice": "Microsoft David Desktop + Ultron FX", "gender": "male", "fx": True},
            ],
            "last_synthesis": dict(self._last_telemetry) if self._last_telemetry else None,
        }

    def select_route(
        self,
        *,
        identity: Optional[str] = None,
        purpose: str = "response",
        online: Optional[bool] = None,
        text: str = "",
    ) -> Dict[str, Any]:
        ident = normalize_identity(identity) or identity_manager.get_identity()
        purp = "intro" if (purpose or "").strip().lower() == "intro" else "response"
        is_online = connectivity_monitor.is_online() if online is None else bool(online)

        if ident == IDENTITY_ULTRON:
            if is_online:
                return {
                    "identity": ident,
                    "purpose": purp,
                    "online": True,
                    "provider": "edge_ultron_male_fx",
                    "voice": pick_ultron_edge_voice(text),
                    "gender": "male",
                    "fx": True,
                }
            return {
                "identity": ident,
                "purpose": purp,
                "online": False,
                "provider": "sapi5_ultron_offline_fx",
                "voice": "Microsoft David Desktop + Ultron FX",
                "gender": "male",
                "fx": True,
            }

        # JARVIS
        if not is_online:
            return {
                "identity": ident,
                "purpose": purp,
                "online": False,
                "provider": "sapi5_jarvis_offline_male",
                "voice": "Microsoft David Desktop",
                "gender": "male",
                "fx": False,
            }
        if purp == "intro":
            return {
                "identity": ident,
                "purpose": "intro",
                "online": True,
                "provider": "sapi5_jarvis_intro_male",
                "voice": "Microsoft David Desktop",
                "gender": "male",
                "fx": False,
            }
        return {
            "identity": ident,
            "purpose": "response",
            "online": True,
            "provider": "fish_audio_jarvis_female",
            "voice": "Sarah",
            "gender": "female",
            "fx": False,
        }

    async def _synthesize_edge_ultron(self, text: str) -> Tuple[bytes, str]:
        import edge_tts

        voice_name = pick_ultron_edge_voice(text)
        comm = edge_tts.Communicate(
            text=text,
            voice=voice_name,
            rate=ULTRON_EDGE_RATE,
            pitch=ULTRON_EDGE_PITCH,
        )
        mp3_buf = bytearray()

        async def _collect() -> None:
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    mp3_buf.extend(chunk["data"])

        # Bound Edge WebSocket latency so slow responses drop cleanly to local SAPI5 David + FX (~240ms)
        await asyncio.wait_for(_collect(), timeout=2.6)
        if not mp3_buf:
            raise RuntimeError("Edge TTS returned empty audio stream.")
        wav_fx = await asyncio.to_thread(_apply_fx_to_audio_bytes, bytes(mp3_buf), fx_amount=ULTRON_FX_AMOUNT)
        return wav_fx, voice_name

    def _check_dedup(self, key: Tuple[str, str, bool, str]) -> Optional[VoiceSynthesisResult]:
        now = time.time()
        with self._lock:
            # Prune expired entries
            expired = [k for k, (ts, _) in self._dedup_cache.items() if now - ts > _DEDUP_WINDOW_SEC]
            for k in expired:
                self._dedup_cache.pop(k, None)
            hit = self._dedup_cache.get(key)
            if hit and (now - hit[0]) <= _DEDUP_WINDOW_SEC:
                orig = hit[1]
                return VoiceSynthesisResult(
                    audio_bytes=orig.audio_bytes,
                    media_type=orig.media_type,
                    fmt=orig.fmt,
                    provider=orig.provider,
                    voice=orig.voice,
                    identity=orig.identity,
                    purpose=orig.purpose,
                    online=orig.online,
                    gender=orig.gender,
                    fx_applied=orig.fx_applied,
                    deduped=True,
                    latency_ms=0.0,
                )
        return None

    def _store_result(self, key: Tuple[str, str, bool, str], res: VoiceSynthesisResult) -> None:
        with self._lock:
            self._dedup_cache[key] = (time.time(), res)
            self._last_telemetry = {
                "provider": res.provider,
                "voice": res.voice,
                "identity": res.identity,
                "purpose": res.purpose,
                "online": res.online,
                "gender": res.gender,
                "fx_applied": res.fx_applied,
                "deduped": res.deduped,
                "bytes": len(res.audio_bytes),
                "format": res.fmt,
                "latency_ms": res.latency_ms,
                "timestamp": time.time(),
            }

    async def synthesize(
        self,
        text: str,
        *,
        identity: Optional[str] = None,
        purpose: str = "response",
        online: Optional[bool] = None,
        fmt: str = "mp3",
        force_fresh: bool = False,
    ) -> VoiceSynthesisResult:
        clean = _clean_tts_text(text)
        if not clean:
            raise ValueError("TTS text cannot be empty.")

        route = self.select_route(identity=identity, purpose=purpose, online=online, text=clean)
        ident = route["identity"]
        purp = route["purpose"]
        is_online = route["online"]
        dedup_key = (ident, purp, is_online, clean.lower())

        if not force_fresh:
            dup = self._check_dedup(dedup_key)
            if dup is not None:
                logger.info("[PHASE16:VOICE] Deduped identical TTS (%s/%s): %r", ident, purp, clean[:40])
                return dup

        t0 = time.perf_counter()
        audio_bytes = b""
        media_type = "audio/wav"
        out_fmt = "wav"
        provider = route["provider"]
        voice_label = route["voice"]
        gender = route["gender"]
        fx_applied = route["fx"]

        if ident == IDENTITY_ULTRON:
            if is_online:
                try:
                    audio_bytes, voice_label = await self._synthesize_edge_ultron(clean)
                    provider = "edge_ultron_male_fx"
                    media_type = "audio/wav"
                    out_fmt = "wav"
                    fx_applied = True
                except Exception as exc:
                    logger.warning("[PHASE16:VOICE] Edge TTS Ultron error, using SAPI5 David+FX fallback: %s", exc)
                    raw_wav, actual_v = await asyncio.to_thread(_sapi5_synthesize_wav, clean, gender_pref="male", rate=166)
                    if not raw_wav:
                        raise RuntimeError(f"ULTRON TTS failed (Edge & SAPI5): {exc}") from exc
                    audio_bytes = await asyncio.to_thread(_apply_fx_to_audio_bytes, raw_wav, fx_amount=ULTRON_FX_AMOUNT)
                    provider = "sapi5_ultron_offline_fx"
                    voice_label = f"{actual_v or 'Microsoft David Desktop'} + Ultron FX"
                    media_type = "audio/wav"
                    out_fmt = "wav"
                    fx_applied = True
            else:
                raw_wav, actual_v = await asyncio.to_thread(_sapi5_synthesize_wav, clean, gender_pref="male", rate=166)
                if not raw_wav:
                    raise RuntimeError("ULTRON offline SAPI5 synthesis returned empty audio.")
                audio_bytes = await asyncio.to_thread(_apply_fx_to_audio_bytes, raw_wav, fx_amount=ULTRON_FX_AMOUNT)
                provider = "sapi5_ultron_offline_fx"
                voice_label = f"{actual_v or 'Microsoft David Desktop'} + Ultron FX"
                media_type = "audio/wav"
                out_fmt = "wav"
                fx_applied = True
        else:
            # JARVIS identity
            if not is_online or purp == "intro":
                audio_bytes, actual_v = await asyncio.to_thread(_sapi5_synthesize_wav, clean, gender_pref="male", rate=178)
                if not audio_bytes:
                    raise RuntimeError("JARVIS SAPI5 male voice synthesis returned empty audio.")
                provider = "sapi5_jarvis_intro_male" if is_online else "sapi5_jarvis_offline_male"
                voice_label = actual_v or "Microsoft David Desktop"
                gender = "male"
                media_type = "audio/wav"
                out_fmt = "wav"
                fx_applied = False
            else:
                # JARVIS online command response -> Fish Audio configured female voice ('Sarah')
                from ..services.fish_audio_service import fish_audio_service

                if fish_audio_service.is_available:
                    try:
                        audio_bytes = await fish_audio_service.generate_speech(clean, fmt or "mp3")
                        provider = "fish_audio_jarvis_female"
                        voice_label = "Sarah"
                        gender = "female"
                        media_type = "audio/mpeg"
                        out_fmt = fmt or "mp3"
                        fx_applied = False
                    except Exception as exc:
                        logger.warning(
                            "[PHASE16:VOICE] Fish Audio transient error online; using same-gender female SAPI5 Zira fallback: %s",
                            exc,
                        )
                        audio_bytes, actual_v = await asyncio.to_thread(_sapi5_synthesize_wav, clean, gender_pref="female", rate=178)
                        if not audio_bytes:
                            raise RuntimeError(f"Fish Audio error and female fallback failed: {exc}") from exc
                        provider = "sapi5_jarvis_online_female_fallback"
                        voice_label = actual_v or "Microsoft Zira Desktop"
                        gender = "female"
                        media_type = "audio/wav"
                        out_fmt = "wav"
                        fx_applied = False
                else:
                    # Key absent -> preserve same-gender online response voice (Zira)
                    audio_bytes, actual_v = await asyncio.to_thread(_sapi5_synthesize_wav, clean, gender_pref="female", rate=178)
                    if not audio_bytes:
                        raise RuntimeError("Fish Audio is not configured and SAPI5 female fallback failed.")
                    provider = "sapi5_jarvis_online_female_fallback"
                    voice_label = actual_v or "Microsoft Zira Desktop"
                    gender = "female"
                    media_type = "audio/wav"
                    out_fmt = "wav"
                    fx_applied = False

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result = VoiceSynthesisResult(
            audio_bytes=audio_bytes,
            media_type=media_type,
            fmt=out_fmt,
            provider=provider,
            voice=voice_label,
            identity=ident,
            purpose=purp,
            online=is_online,
            gender=gender,
            fx_applied=fx_applied,
            deduped=False,
            latency_ms=latency_ms,
        )
        self._store_result(dedup_key, result)
        logger.info(
            "[PHASE16:VOICE] id=%s online=%s purpose=%s -> %s (%s, %s bytes, %.0fms)",
            ident, is_online, purp, provider, voice_label, len(audio_bytes), latency_ms,
        )
        return result


dual_voice_engine = DualVoiceEngine()
