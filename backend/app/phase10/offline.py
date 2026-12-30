"""JARVIS Phase 10 — Local & Offline Intelligence (7.63 GB RAM Laptop Optimized).

Adapted in pure Python from OpenJarvis (`Apache License 2.0`):
  - Hardware telemetry & memory-pressure auto-unloading
  - Offline speech-to-text via pre-cached `faster-whisper` (`tiny.en` / `tiny` / `small`)
    decoded through PyAV (`av`) so zero extra system binaries are required
  - Optional offline Windows SAPI5 TTS fallback (`pyttsx3`) strictly secondary to Fish Audio
  - Optional Ollama localhost engine connector (when installed & free RAM permits; never forces
    tiny 1B-2B models onto complex multi-file software engineering)
  - Offline local RAG + deterministic assistant responder when internet/cloud APIs are offline
"""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import psutil

from ..config import settings

logger = logging.getLogger("jarvis.phase10.offline")

_MIN_WHISPER_FREE_RAM_GB = 0.45
_MIN_SMALL_WHISPER_RAM_GB = 1.25
_MIN_OLLAMA_FREE_RAM_GB = 1.20
_IDLE_UNLOAD_SEC = 300.0
_HF_HUB_DIR = Path.home() / ".cache" / "huggingface" / "hub"


def _discover_cached_whisper_models() -> List[str]:
    found: List[str] = []
    if not _HF_HUB_DIR.exists():
        return found
    for name in ("tiny.en", "tiny", "small", "base.en", "base", "medium"):
        folder = _HF_HUB_DIR / f"models--Systran--faster-whisper-{name}"
        if folder.exists():
            # Verify snapshot weights exist cleanly
            if any(folder.rglob("model.bin")):
                found.append(name)
    return found


class OfflineIntelligenceManager:
    """Hardware-aware offline STT, SAPI5 TTS fallback, optional Ollama client, and local responder."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._whisper_model: Any = None
        self._whisper_model_name: str = ""
        self._whisper_last_used: float = 0.0
        self._ollama_url: str = os.getenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
        self._cached_ollama_models: List[Dict[str, Any]] = []
        self._last_ollama_probe: float = 0.0

    # ── Hardware Telemetry ──────────────────────────────────────────────
    def get_hardware_profile(self) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(str(settings.PROJECT_ROOT))
        cached_whisper = _discover_cached_whisper_models()
        return {
            "cpu_cores_logical": psutil.cpu_count(logical=True) or 0,
            "cpu_cores_physical": psutil.cpu_count(logical=False) or 0,
            "ram_total_gb": round(vm.total / (1024 ** 3), 2),
            "ram_available_gb": round(vm.available / (1024 ** 3), 2),
            "ram_used_percent": round(vm.percent, 1),
            "disk_free_gb": round(disk.free / (1024 ** 3), 2),
            "cached_whisper_models": cached_whisper,
            "loaded_whisper_model": self._whisper_model_name or None,
            "ollama_binary_installed": bool(shutil.which("ollama")),
            "sapi5_available": self._check_sapi5_available(),
        }

    @staticmethod
    def _check_sapi5_available() -> bool:
        try:
            import pyttsx3  # noqa: F401
            return True
        except Exception:
            return False

    # ── Optional Ollama Connector (localhost only, RAM-guarded) ─────────
    def list_ollama_models_cached(self, ttl_sec: float = 12.0) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if (now - self._last_ollama_probe) < ttl_sec:
                return list(self._cached_ollama_models)
        models = self.probe_ollama_models(timeout_sec=0.8)
        with self._lock:
            self._cached_ollama_models = models
            self._last_ollama_probe = now
        return list(models)

    def probe_ollama_models(self, timeout_sec: float = 1.5) -> List[Dict[str, Any]]:
        try:
            with httpx.Client(timeout=timeout_sec) as cli:
                resp = cli.get(f"{self._ollama_url}/api/tags")
                if resp.status_code != 200:
                    return []
                data = resp.json() or {}
                out: List[Dict[str, Any]] = []
                for item in data.get("models") or []:
                    size_b = int(item.get("size") or 0)
                    out.append(
                        {
                            "name": str(item.get("name") or ""),
                            "size_gb": round(size_b / (1024 ** 3), 2),
                            "modified_at": item.get("modified_at", ""),
                        }
                    )
                return out
        except Exception:
            return []

    def generate_ollama_sync(
        self,
        prompt: str,
        *,
        model: str = "qwen2.5:1.5b",
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        max_tokens: int = 800,
    ) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        free_gb = vm.available / (1024 ** 3)
        if free_gb < _MIN_OLLAMA_FREE_RAM_GB:
            return {
                "success": False,
                "error": (
                    f"Available RAM ({free_gb:.2f} GB) is below safe local LLM threshold "
                    f"({_MIN_OLLAMA_FREE_RAM_GB:.2f} GB) on this 7.6 GB laptop."
                ),
            }
        messages: List[Dict[str, str]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        for h in (history or [])[-6:]:
            role = "user" if h.get("role") == "user" else "assistant"
            txt = (h.get("content") or "").strip()
            if txt:
                messages.append({"role": role, "content": txt})
        messages.append({"role": "user", "content": prompt})

        # Unload right away after turn when free RAM is tight (< 1.8 GB)
        keep_alive = "0s" if free_gb < 1.8 else "2m"
        t0 = time.time()
        try:
            with httpx.Client(timeout=45.0) as cli:
                resp = cli.post(
                    f"{self._ollama_url}/api/chat",
                    json={
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "keep_alive": keep_alive,
                        "options": {"num_predict": max_tokens, "temperature": 0.4},
                    },
                )
                resp.raise_for_status()
                body = resp.json()
                txt = ((body.get("message") or {}).get("content") or "").strip()
                if not txt:
                    return {"success": False, "error": "Empty Ollama response"}
                lat = time.time() - t0
                return {
                    "success": True,
                    "provider": "ollama",
                    "model": model,
                    "text": txt,
                    "latency_sec": round(lat, 3),
                    "prompt_tokens": int(body.get("prompt_eval_count") or 0),
                    "completion_tokens": int(body.get("eval_count") or 0),
                }
        except Exception as exc:
            return {"success": False, "error": f"Ollama call failed: {exc}"}

    def unload_ollama_models(self) -> List[str]:
        unloaded: List[str] = []
        for m in self.probe_ollama_models(timeout_sec=1.0):
            name = m.get("name")
            if not name:
                continue
            try:
                with httpx.Client(timeout=2.0) as cli:
                    cli.post(
                        f"{self._ollama_url}/api/generate",
                        json={"model": name, "keep_alive": 0},
                    )
                unloaded.append(name)
            except Exception:
                continue
        return unloaded

    # ── Cached Faster-Whisper Offline STT (Phase 22: English-Only Optimized) ──
    def _select_whisper_model(self, language: str = "en") -> Optional[str]:
        cached = _discover_cached_whisper_models()
        if not cached:
            return None
        for pref in ("tiny.en", "tiny", "base.en", "base", "small"):
            if pref in cached:
                return pref
        return cached[0]

    def _get_or_load_whisper(self, language: str = "en") -> Any:
        with self._lock:
            free_gb = psutil.virtual_memory().available / (1024 ** 3)
            if self._whisper_model is not None:
                self._whisper_last_used = time.time()
                return self._whisper_model
            # Strictly mutual exclusion on 7.63 GB RAM: always evict Qwen before loading Whisper
            try:
                from ..phase11.local_llm import local_llm_engine

                if local_llm_engine.unload_model():
                    free_gb = psutil.virtual_memory().available / (1024 ** 3)
            except Exception:
                pass
            if free_gb < _MIN_WHISPER_FREE_RAM_GB:
                raise RuntimeError(
                    f"Insufficient free RAM ({free_gb:.2f} GB) to load local Whisper safely."
                )
            model_name = self._select_whisper_model(language="en")
            if not model_name:
                raise RuntimeError("No locally cached faster-whisper models found.")
            from faster_whisper import WhisperModel

            t0 = time.time()
            self._whisper_model = WhisperModel(
                model_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=4,
                local_files_only=True,
            )
            self._whisper_model_name = model_name
            self._whisper_last_used = time.time()
            logger.info(
                "[OFFLINE_STT] Loaded cached faster-whisper '%s' in %.2fs (free RAM=%.2f GB)",
                model_name,
                time.time() - t0,
                free_gb,
            )
            return self._whisper_model

    @staticmethod
    def _decode_audio_to_float32_16k(audio_bytes: bytes) -> Any:
        """Decode WAV/WebM/OGG/MP3 in-memory via PyAV (`av`) -> 16kHz mono float32 numpy array."""
        import numpy as np

        try:
            import av

            resampler = av.audio.resampler.AudioResampler(format="flt", layout="mono", rate=16000)
            chunks = []
            with av.open(io.BytesIO(audio_bytes)) as container:
                stream = next((s for s in container.streams if s.type == "audio"), None)
                if stream is None:
                    raise RuntimeError("Audio stream missing")
                for frame in container.decode(stream):
                    out_frames = resampler.resample(frame)
                    for of in (out_frames if isinstance(out_frames, list) else [out_frames]):
                        arr = of.to_ndarray()
                        chunks.append(arr.reshape(-1).astype(np.float32))
            if not chunks:
                return np.zeros(0, dtype=np.float32)
            return np.concatenate(chunks)
        except Exception:
            # Direct pure-Python PCM WAV fallback if PyAV fails
            import wave

            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                raw = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                pcm = pcm.reshape(-1, ch).mean(axis=1)
            if sr != 16000 and len(pcm) > 0:
                idx = np.linspace(0, len(pcm) - 1, int(len(pcm) * 16000 / sr))
                pcm = np.interp(idx, np.arange(len(pcm)), pcm).astype(np.float32)
            return pcm

    def transcribe_offline_sync(
        self, audio_bytes: bytes, mime_type: str = "audio/webm", language: str = "en"
    ) -> Dict[str, Any]:
        if not audio_bytes:
            return {"text": "", "language": "en", "provider": "faster_whisper_offline"}
        model = self._get_or_load_whisper(language="en")
        audio_f32 = self._decode_audio_to_float32_16k(audio_bytes)
        if len(audio_f32) < 800:
            return {"text": "", "language": "en", "provider": f"faster_whisper:{self._whisper_model_name}"}

        segments, _info = model.transcribe(
            audio_f32,
            beam_size=1,
            language="en",
            vad_filter=True,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
        self._whisper_last_used = time.time()
        return {
            "text": text,
            "language": "en",
            "provider": f"faster_whisper:{self._whisper_model_name}",
            "offline": True,
        }

    def unload_models(self, *, force: bool = True) -> Dict[str, Any]:
        unloaded_whisper = False
        with self._lock:
            if self._whisper_model is not None:
                idle_sec = time.time() - self._whisper_last_used
                if force or idle_sec >= _IDLE_UNLOAD_SEC:
                    self._whisper_model = None
                    self._whisper_model_name = ""
                    unloaded_whisper = True
        ollama_unloaded = self.unload_ollama_models() if force else []
        if unloaded_whisper:
            import gc
            gc.collect()
        return {
            "whisper_unloaded": unloaded_whisper,
            "ollama_unloaded": ollama_unloaded,
        }

    def check_memory_pressure_and_unload(self, min_free_gb: float = 0.70) -> Dict[str, Any]:
        free_gb = psutil.virtual_memory().available / (1024 ** 3)
        if free_gb < min_free_gb:
            res = self.unload_models(force=True)
            res["triggered"] = True
            res["free_ram_gb"] = round(free_gb, 2)
            return res
        return {"triggered": False, "free_ram_gb": round(free_gb, 2), "whisper_unloaded": False}

    # ── Optional Offline Windows SAPI5 TTS Fallback ──────────────────────
    def synthesize_offline_tts_wav(self, text: str) -> bytes:
        """Synthesize offline WAV speech via Windows SAPI5 (`pyttsx3`). Fish Audio stays primary."""
        clean = re.sub(r"[`*#_~]+", "", (text or "").strip())
        if not clean:
            return b""
        import pyttsx3

        tmp_dir = Path(settings.DATA_DIR) / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out_path = tmp_dir / f"sapi5_{uuid.uuid4().hex[:10]}.wav"
        try:
            engine = pyttsx3.init()
            try:
                engine.setProperty("rate", 178)
                voices = engine.getProperty("voices") or []
                for v in voices:
                    if "david" in str(getattr(v, "name", "")).lower():
                        engine.setProperty("voice", v.id)
                        break
            except Exception:
                pass
            engine.save_to_file(clean, str(out_path))
            engine.runAndWait()
            try:
                engine.stop()
            except Exception:
                pass
            if out_path.exists() and out_path.stat().st_size > 44:
                return out_path.read_bytes()
            return b""
        finally:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ── Offline Conversational Fallback (RAG + Local Intelligence) ──────
    def generate_offline_response(self, query: str) -> Dict[str, Any]:
        """Honest offline fallback using FTS5 memory/RAG + local telemetry when cloud APIs are offline."""
        q = (query or "").strip()
        ql = q.lower()

        # Check time/date deterministically
        if re.search(r"\b(what time|current time|time now|what day|today'?s date|current date)\b", ql):
            now = datetime.now()
            return {
                "success": True,
                "provider": "offline_local",
                "text": f"Offline local clock: it is {now.strftime('%I:%M %p on %A, %B %d, %Y')}, sir.",
            }

        # Check local hardware / RAM status
        if re.search(r"\b(ram|memory usage|cpu|disk|system status|hardware|offline status)\b", ql):
            hw = self.get_hardware_profile()
            return {
                "success": True,
                "provider": "offline_local",
                "text": (
                    f"Operating in offline local mode, sir. Available RAM is {hw['ram_available_gb']} GB "
                    f"of {hw['ram_total_gb']} GB ({hw['ram_used_percent']}% used), free disk is "
                    f"{hw['disk_free_gb']} GB, and cached Whisper models ready: "
                    f"{', '.join(hw['cached_whisper_models']) or 'none'}."
                ),
            }

        # Query Phase 8 FTS5 memory & indexed RAG documents
        snippets: List[str] = []
        try:
            from ..phase8.memory_rag import memory_rag

            mem_hits = memory_rag.memory.search(q, limit=3)
            for m in mem_hits:
                snippets.append(f"Memory [{m.get('key')}]: {m.get('value')}")
            doc_hits = memory_rag.knowledge.search(q, limit=2)
            for d in doc_hits:
                snippets.append(f"Document ({d.get('citation') or d.get('name')}): {str(d.get('content') or '')[:220]}")
        except Exception:
            pass

        if snippets:
            joined = "\n".join(f"- {s}" for s in snippets[:4])
            return {
                "success": True,
                "provider": "offline_local_rag",
                "text": (
                    "Cloud AI providers are currently unreachable, sir, so I searched your local offline "
                    f"memory and document knowledge:\n{joined}"
                ),
            }

        return {
            "success": True,
            "provider": "offline_local",
            "text": (
                "Cloud AI providers are currently unreachable and no Ollama local model is running, sir. "
                "Local desktop automation, reminders, Faster-Whisper voice transcription, SAPI5 voice fallback, "
                "and offline FTS5 memory search remain operational."
            ),
        }

    def get_status(self) -> Dict[str, Any]:
        hw = self.get_hardware_profile()
        ollama_models = self.list_ollama_models_cached()
        return {
            "hardware": hw,
            "offline_stt_ready": bool(hw["cached_whisper_models"]),
            "offline_tts_ready": bool(hw["sapi5_available"]),
            "ollama_ready": bool(ollama_models),
            "ollama_models": ollama_models,
            "fish_audio_primary": True,
            "local_coding_policy": (
                "Small local models (<3B Q4) disabled for multi-file React/FastAPI engineering to protect "
                "7.6 GB RAM stability and code reliability."
            ),
        }


offline_intelligence = OfflineIntelligenceManager()
