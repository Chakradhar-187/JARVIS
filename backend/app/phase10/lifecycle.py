"""JARVIS Phase 10 — Resource Lifecycle, Single-Instance PID Guard & Opt-In Windows Startup.

Ensures clean startup/shutdown, prevents duplicate backend processes, tracks/reclaims RAM
on a 7.63 GB laptop by unloading local STT/Ollama models under memory pressure, and provides
optional per-user Windows login startup registration (DISABLED by default, gated cleanly).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import psutil

from ..config import settings
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.types import SecurityEventType

logger = logging.getLogger("jarvis.phase10.lifecycle")

PID_FILE_PATH = (Path(settings.DATA_DIR) / "jarvis_backend.pid").resolve()
STARTUP_SCRIPT_PATH = (Path(settings.PROJECT_ROOT) / "deploy" / "windows" / "jarvis-startup.ps1").resolve()
RUN_REG_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_VALUE = "JARVIS_DESKTOP"


class StartupManager:
    """Per-user opt-in Windows Run registry manager (disabled by default)."""

    def __init__(self, reg_subkey: str = RUN_REG_SUBKEY, reg_value: str = RUN_REG_VALUE) -> None:
        self.reg_subkey = reg_subkey
        self.reg_value = reg_value

    def get_startup_command(self) -> str:
        script = STARTUP_SCRIPT_PATH
        return (
            f'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
            f'-File "{script}" -Background'
        )

    def get_status(self) -> Dict[str, Any]:
        registered = False
        registered_cmd = ""
        error = ""
        if sys.platform == "win32":
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.reg_subkey, 0, winreg.KEY_READ) as key:
                    val, _ = winreg.QueryValueEx(key, self.reg_value)
                    registered = True
                    registered_cmd = str(val or "")
            except FileNotFoundError:
                registered = False
            except Exception as exc:
                error = str(exc)
        return {
            "enabled": registered,
            "script_exists": STARTUP_SCRIPT_PATH.exists(),
            "script_path": str(STARTUP_SCRIPT_PATH),
            "command": registered_cmd or self.get_startup_command(),
            "error": error,
        }

    def set_enabled(self, enable: bool, *, source: str = "hud_api") -> Dict[str, Any]:
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "error": "Blocked: Emergency Stop is active, sir."}
        if sys.platform != "win32":
            return {"success": False, "error": "Windows Startup management requires Windows."}
        try:
            import winreg

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.reg_subkey, 0, winreg.KEY_SET_VALUE) as key:
                if enable:
                    cmd = self.get_startup_command()
                    winreg.SetValueEx(key, self.reg_value, 0, winreg.REG_SZ, cmd)
                else:
                    try:
                        winreg.DeleteValue(key, self.reg_value)
                    except FileNotFoundError:
                        pass

            audit_logger.log_event(
                SecurityEventType.TOOL_EXECUTED,
                source=source,
                action="windows_startup_toggle",
                status="enabled" if enable else "disabled",
                content_preview=self.reg_value,
                action_taken="enabled" if enable else "disabled",
            )
            st = self.get_status()
            st["success"] = True
            return st
        except Exception as exc:
            return {"success": False, "error": f"Failed updating Windows Startup entry: {exc}"}


class ResourceLifecycleManager:
    """Single-instance PID guard, RAM pressure reclamation, and clean shutdown."""

    def __init__(self, pid_file: Path = PID_FILE_PATH) -> None:
        self.pid_file = pid_file
        self._lock = threading.RLock()
        self._started_at: float = time.time()
        self._owns_pid_lock: bool = False
        self.startup = StartupManager()

    def check_existing_instance(self) -> Dict[str, Any]:
        """Check whether a live JARVIS backend process already holds the PID file."""
        cur_pid = os.getpid()
        if not self.pid_file.exists():
            return {"duplicate_running": False, "current_pid": cur_pid, "existing_pid": None}
        try:
            raw = self.pid_file.read_text(encoding="utf-8", errors="ignore").strip()
            old_pid = int(raw)
        except Exception:
            return {"duplicate_running": False, "current_pid": cur_pid, "existing_pid": None}

        if old_pid == cur_pid:
            return {"duplicate_running": False, "current_pid": cur_pid, "existing_pid": old_pid}
        if psutil.pid_exists(old_pid):
            try:
                proc = psutil.Process(old_pid)
                cmdline = " ".join(proc.cmdline()).lower()
                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE and (
                    "uvicorn" in cmdline or "python" in cmdline or "jarvis" in cmdline
                ):
                    return {
                        "duplicate_running": True,
                        "current_pid": cur_pid,
                        "existing_pid": old_pid,
                    }
            except Exception:
                pass
        return {"duplicate_running": False, "current_pid": cur_pid, "existing_pid": None}

    def acquire_pid_lock(self, *, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            chk = self.check_existing_instance()
            if chk["duplicate_running"] and not force:
                return {"acquired": False, **chk}
            self.pid_file.parent.mkdir(parents=True, exist_ok=True)
            self.pid_file.write_text(str(os.getpid()), encoding="utf-8")
            self._owns_pid_lock = True
            return {"acquired": True, "current_pid": os.getpid(), "existing_pid": None, "duplicate_running": False}

    def release_pid_lock(self) -> None:
        with self._lock:
            if not self._owns_pid_lock:
                return
            try:
                if self.pid_file.exists():
                    raw = self.pid_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw == str(os.getpid()):
                        self.pid_file.unlink(missing_ok=True)
            except Exception:
                pass
            self._owns_pid_lock = False

    def reclaim_memory_if_needed(self, min_free_gb: float = 0.75) -> Dict[str, Any]:
        from .offline import offline_intelligence

        res = offline_intelligence.check_memory_pressure_and_unload(min_free_gb=min_free_gb)
        try:
            from ..phase11.local_llm import local_llm_engine

            res["local_llm_reclaim"] = local_llm_engine.reclaim_if_needed(force_if_critical=True)
        except Exception:
            pass
        return res

    def shutdown_cleanup(self) -> Dict[str, Any]:
        from .offline import offline_intelligence

        unloaded = offline_intelligence.unload_models(force=True)
        try:
            from ..phase11.local_llm import local_llm_engine

            unloaded["local_llm_unloaded"] = local_llm_engine.unload_model()
        except Exception:
            pass
        try:
            from ..phase6.process_manager import managed_process_manager

            managed_process_manager.stop_all()
        except Exception:
            pass
        self.release_pid_lock()
        return {"unloaded": unloaded, "pid_released": True}

    def get_status(self) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        proc = psutil.Process(os.getpid())
        mem_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
        pid_info = self.check_existing_instance()
        return {
            "pid": os.getpid(),
            "uptime_sec": round(time.time() - self._started_at, 1),
            "process_rss_mb": mem_mb,
            "system_ram_available_gb": round(vm.available / (1024 ** 3), 2),
            "system_ram_total_gb": round(vm.total / (1024 ** 3), 2),
            "system_ram_used_percent": round(vm.percent, 1),
            "duplicate_instance_detected": pid_info["duplicate_running"],
            "startup": self.startup.get_status(),
        }


lifecycle_manager = ResourceLifecycleManager()
