"""
Phase 21 Adaptive Performance Manager for Intel Core i3-1315U / 8 GB RAM Windows 11.

Guarantees:
  - Read-only telemetry across CPU, RAM, swap, disk, GPU (cached), and top processes.
  - NEVER terminates unrelated Windows processes.
  - Dynamic profile selection: 'balanced' | 'lightweight' | 'critical' (auto or explicit override).
  - Enforces mutual exclusion and idle eviction across local heavy models
    (Qwen2.5-1.5B GGUF, Faster-Whisper, ONNX Voice ID, Phase 14 FrameRing).
  - Persists user override in backend/data/phase21_perf_prefs.json (git-ignored).
"""

from __future__ import annotations

import gc
import json
import logging
import os
import platform
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

from ..config import settings

logger = logging.getLogger("jarvis.phase21.perf")

PREFS_PATH = (Path(settings.DATA_DIR) / "phase21_perf_prefs.json").resolve()
LIGHTWEIGHT_FREE_MB = 1400.0
LIGHTWEIGHT_USED_PCT = 80.0
CRITICAL_FREE_MB = 550.0


class AdaptivePerformanceManager:
    def __init__(self, *, prefs_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._prefs_path = (prefs_path or PREFS_PATH).resolve()
        self._mode_override: str = "auto"  # "auto" | "balanced" | "lightweight"
        self._gpu_cache: Optional[Dict[str, Any]] = None
        self._gpu_warming = False
        self._top_procs_cache: List[Dict[str, Any]] = []
        self._top_procs_at: float = 0.0
        self._top_procs_warming = False
        self._last_reclaim_at: float = 0.0
        self._last_reclaim_mb: float = 0.0
        self._load_prefs()

    def _load_prefs(self) -> None:
        try:
            if self._prefs_path.exists():
                raw = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                m = str(raw.get("mode") or "auto").lower().strip()
                if m in ("auto", "balanced", "lightweight"):
                    self._mode_override = m
        except Exception:
            pass

    def _save_prefs(self) -> None:
        try:
            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._prefs_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"mode": self._mode_override}, indent=2), encoding="utf-8")
            os.replace(tmp, self._prefs_path)
        except Exception as exc:
            logger.debug("Could not persist perf prefs: %s", exc)

    def set_mode(self, mode: str) -> Dict[str, Any]:
        norm = (mode or "auto").lower().strip()
        if norm not in ("auto", "balanced", "lightweight"):
            raise ValueError(f"Unsupported performance mode: {mode!r}")
        with self._lock:
            self._mode_override = norm
            self._save_prefs()
        if norm == "lightweight":
            self.reclaim_memory(reason="user_lightweight_mode", aggressive=False)
        return self.get_telemetry(include_processes=False)

    def _warm_top_procs_bg(self) -> None:
        rows = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                mi = p.info["memory_info"]
                if mi:
                    rows.append((mi.rss / (1024 * 1024), p.info["pid"], p.info["name"] or "unknown"))
            except Exception:
                continue
        rows.sort(reverse=True)
        top = [{"name": n, "pid": pid, "rss_mb": round(mb, 1)} for mb, pid, n in rows[:8]]
        with self._lock:
            self._top_procs_cache = top
            self._top_procs_at = time.time()
            self._top_procs_warming = False

    def _warm_gpu_bg(self) -> None:
        info: Dict[str, Any] = {"name": "Integrated GPU", "driver": None, "vram_mb": None}
        if platform.system() == "Windows":
            try:
                out = subprocess.check_output(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Get-CimInstance Win32_VideoController | Select-Object -First 1 Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress",
                    ],
                    text=True,
                    timeout=5,
                )
                raw = json.loads(out.strip()) if out.strip() else {}
                info = {
                    "name": str(raw.get("Name") or "Integrated GPU"),
                    "driver": str(raw.get("DriverVersion") or ""),
                    "vram_mb": round(float(raw.get("AdapterRAM") or 0) / (1024 * 1024), 1) or None,
                }
            except Exception:
                pass
        with self._lock:
            self._gpu_cache = info
            self._gpu_warming = False

    def _get_gpu_info(self) -> Dict[str, Any]:
        with self._lock:
            if self._gpu_cache is not None:
                return dict(self._gpu_cache)
            if not self._gpu_warming:
                self._gpu_warming = True
                threading.Thread(target=self._warm_gpu_bg, daemon=True).start()
        return {"name": "Detecting GPU...", "driver": None, "vram_mb": None}

    def compute_profile(self, *, free_mb: Optional[float] = None, used_pct: Optional[float] = None) -> str:
        vm = psutil.virtual_memory()
        fm = float(free_mb) if free_mb is not None else vm.available / (1024 * 1024)
        up = float(used_pct) if used_pct is not None else float(vm.percent)
        if fm < CRITICAL_FREE_MB:
            return "critical"
        with self._lock:
            ov = self._mode_override
        if ov == "lightweight":
            return "lightweight"
        if ov == "balanced":
            return "balanced"
        if fm < LIGHTWEIGHT_FREE_MB or up >= LIGHTWEIGHT_USED_PCT:
            return "lightweight"
        return "balanced"

    def recommended_local_llm_settings(self) -> Dict[str, Any]:
        prof = self.compute_profile()
        phys = psutil.cpu_count(logical=False) or 4
        if prof == "critical":
            return {
                "profile": prof,
                "allow_load": False,
                "n_ctx": 1024,
                "n_batch": 128,
                "n_threads": max(2, min(4, phys)),
                "idle_unload_sec": 20.0,
            }
        if prof == "lightweight":
            return {
                "profile": prof,
                "allow_load": True,
                "n_ctx": 1024,
                "n_batch": 128,
                "n_threads": max(2, min(4, phys)),
                "idle_unload_sec": 35.0,
            }
        return {
            "profile": prof,
            "allow_load": True,
            "n_ctx": 2048,
            "n_batch": 256,
            "n_threads": max(2, min(4, phys)),
            "idle_unload_sec": 120.0,
        }

    def reclaim_memory(self, *, reason: str = "manual", aggressive: bool = False) -> Dict[str, Any]:
        """Unload idle JARVIS models & purge transient buffers. Never touches other Windows apps."""
        before_mb = psutil.virtual_memory().available / (1024 * 1024)
        actions: List[str] = []

        # 1. Clear Phase 14 FrameRing screenshot cache
        try:
            from ..phase14.change_gate import change_gate

            change_gate.purge()
            actions.append("purged_frame_ring")
        except Exception:
            pass

        # 2. Unload Faster-Whisper if cached
        try:
            from ..phase10.offline import offline_intelligence

            if offline_intelligence.unload_models(force=aggressive):
                actions.append("unloaded_whisper")
        except Exception:
            pass

        # 3. Unload Qwen2.5-1.5B GGUF if aggressive or idle/low-RAM
        try:
            from ..phase11.local_llm import local_llm_engine

            if aggressive:
                if local_llm_engine.unload_model():
                    actions.append("unloaded_local_qwen")
            else:
                res = local_llm_engine.reclaim_if_needed(force_if_critical=True)
                if res.get("unloaded"):
                    actions.append(f"reclaimed_local_qwen:{res.get('reason')}")
        except Exception:
            pass

        # 4. Drop idle ONNX sessions (Voice ID + Screen RapidOCR) under aggressive/critical reclaim
        try:
            from ..phase4.screen.screen_service import screen_service

            if aggressive and screen_service.release_ocr():
                actions.append("released_screen_ocr")
        except Exception:
            pass
        if aggressive:
            try:
                from ..phase17.voice_id import personal_voice_id

                if hasattr(personal_voice_id, "_session") and getattr(personal_voice_id, "_session", None) is not None:
                    personal_voice_id._session = None
                    actions.append("dropped_voiceid_onnx_session")
            except Exception:
                pass

        # 5. Collect Python garbage
        collected = gc.collect()
        actions.append(f"gc_collected:{collected}")

        after_mb = psutil.virtual_memory().available / (1024 * 1024)
        freed_mb = round(max(0.0, after_mb - before_mb), 1)
        with self._lock:
            self._last_reclaim_at = time.time()
            self._last_reclaim_mb = freed_mb
        logger.info("[PHASE21:PERF] Memory reclaim (%s): before=%.1fMB after=%.1fMB freed=%.1fMB actions=%s", reason, before_mb, after_mb, freed_mb, actions)
        return {
            "reason": reason,
            "before_free_mb": round(before_mb, 1),
            "after_free_mb": round(after_mb, 1),
            "freed_mb": freed_mb,
            "actions": actions,
            "profile": self.compute_profile(),
        }

    def get_telemetry(self, *, include_processes: bool = True) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        swap = psutil.swap_memory()
        disk = psutil.disk_usage(str(Path(settings.DATA_DIR).anchor or "C:\\"))
        freq = psutil.cpu_freq()
        me = psutil.Process(os.getpid())
        jarvis_rss_mb = round(me.memory_info().rss / (1024 * 1024), 1)

        orb_info: Dict[str, Any] = {"running": False, "rss_mb": 0.0}
        try:
            from ..phase16.desktop_orb import orb_manager

            st = orb_manager.get_status()
            orb_info = {"running": bool(st.get("running")), "pid": st.get("pid"), "rss_mb": st.get("rss_mb", 0.0)}
        except Exception:
            pass

        top_procs: List[Dict[str, Any]] = []
        if include_processes:
            now_t = time.time()
            with self._lock:
                cached = list(self._top_procs_cache)
                stale = (now_t - self._top_procs_at) > 12.0
                if stale and not self._top_procs_warming:
                    self._top_procs_warming = True
                    threading.Thread(target=self._warm_top_procs_bg, daemon=True).start()
            top_procs = cached

        models_loaded = {"local_qwen": False, "whisper": False}
        try:
            from ..phase11.local_llm import local_llm_engine

            models_loaded["local_qwen"] = bool(local_llm_engine.get_status().get("loaded"))
        except Exception:
            pass
        try:
            from ..phase10.offline import offline_intelligence

            models_loaded["whisper"] = bool(offline_intelligence._whisper_model is not None)
        except Exception:
            pass

        prof = self.compute_profile(free_mb=vm.available / (1024 * 1024), used_pct=vm.percent)
        return {
            "mode_override": self._mode_override,
            "active_profile": prof,
            "cpu": {
                "physical_cores": psutil.cpu_count(logical=False),
                "logical_cores": psutil.cpu_count(logical=True),
                "percent": psutil.cpu_percent(interval=None),
                "freq_mhz": round(freq.current, 1) if freq else None,
            },
            "ram": {
                "total_gb": round(vm.total / (1024 ** 3), 2),
                "available_gb": round(vm.available / (1024 ** 3), 2),
                "used_pct": vm.percent,
                "swap_used_mb": round(swap.used / (1024 * 1024), 1),
            },
            "disk": {
                "free_gb": round(disk.free / (1024 ** 3), 2),
                "used_pct": disk.percent,
            },
            "gpu": self._get_gpu_info(),
            "jarvis_process": {
                "pid": os.getpid(),
                "rss_mb": jarvis_rss_mb,
                "orb": orb_info,
                "models_loaded": models_loaded,
            },
            "top_processes": top_procs,
            "last_reclaim": {
                "at": self._last_reclaim_at,
                "freed_mb": self._last_reclaim_mb,
            },
            "llm_limits": self.recommended_local_llm_settings(),
        }


perf_manager = AdaptivePerformanceManager()
