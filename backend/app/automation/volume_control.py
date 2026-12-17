"""
JARVIS Windows Master Speaker Volume Controller (Windows Core Audio via pycaw)
Supports exact percentage setting (0-100%), relative adjustments, mute/unmute,
verified readback, and active per-process audio session metering (e.g. Chrome YouTube).
"""

import logging
import time
from contextlib import contextmanager
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("jarvis.volume")


@contextmanager
def _com_scope():
    """Initialize COM cleanly on AnyIO/FastAPI worker threads and release only if we initialized it."""
    import comtypes

    did_init = False
    try:
        comtypes.CoInitialize()
        did_init = True
    except OSError:
        # Already initialized with a compatible or different apartment mode on this thread
        did_init = False
    try:
        yield
    finally:
        if did_init:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _get_endpoint_volume():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    devices = AudioUtilities.GetSpeakers()
    if devices is None:
        raise RuntimeError("No default Windows audio output device found.")
    if hasattr(devices, "EndpointVolume") and devices.EndpointVolume is not None:
        return devices.EndpointVolume
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


class VolumeController:

    @staticmethod
    def get_volume() -> Optional[int]:
        try:
            with _com_scope():
                ep = _get_endpoint_volume()
                return int(round(float(ep.GetMasterVolumeLevelScalar()) * 100.0))
        except Exception as e:
            logger.debug(f"get_volume failed: {e}")
            return None

    @staticmethod
    def is_muted() -> Optional[bool]:
        try:
            with _com_scope():
                ep = _get_endpoint_volume()
                return bool(ep.GetMute())
        except Exception as e:
            logger.debug(f"is_muted failed: {e}")
            return None

    def set_volume(self, level: int) -> Dict[str, Any]:
        try:
            raw_level = int(round(float(level)))
        except (TypeError, ValueError):
            return {
                "handled": True,
                "action": "set_volume",
                "success": False,
                "speech_response": "Please specify a valid volume percentage between 0 and 100, sir.",
            }

        if raw_level < 0 or raw_level > 100:
            return {
                "handled": True,
                "action": "set_volume",
                "success": False,
                "speech_response": f"Speaker volume must be between 0 and 100 percent, sir ({raw_level}% is out of range).",
            }

        try:
            with _com_scope():
                ep = _get_endpoint_volume()
                if raw_level > 0:
                    try:
                        if bool(ep.GetMute()):
                            ep.SetMute(0, None)
                    except Exception:
                        pass
                ep.SetMasterVolumeLevelScalar(raw_level / 100.0, None)
                time.sleep(0.06)
                actual = int(round(float(ep.GetMasterVolumeLevelScalar()) * 100.0))
        except Exception as e:
            logger.error(f"set_volume({raw_level}) failed: {e}")
            return {
                "handled": True,
                "action": "set_volume",
                "success": False,
                "error": str(e),
                "speech_response": f"I could not change the Windows speaker volume, sir: {e}",
            }

        if abs(actual - raw_level) <= 2:
            logger.info(f"[VOLUME] Verified master speaker volume={actual}% (target={raw_level}%).")
            return {
                "handled": True,
                "action": "set_volume",
                "success": True,
                "level": actual,
                "speech_response": f"Speaker volume set to {actual} percent, sir.",
            }

        return {
            "handled": True,
            "action": "set_volume",
            "success": False,
            "level": actual,
            "speech_response": f"I attempted to set speaker volume to {raw_level}%, sir, but Windows reports {actual}%.",
        }

    def adjust_volume(self, delta: int) -> Dict[str, Any]:
        cur = self.get_volume()
        if cur is None:
            return {
                "handled": True,
                "action": "adjust_volume",
                "success": False,
                "speech_response": "I could not read the current Windows speaker volume, sir.",
            }
        target = max(0, min(100, cur + int(delta)))
        return self.set_volume(target)

    def set_mute(self, muted: bool) -> Dict[str, Any]:
        try:
            with _com_scope():
                ep = _get_endpoint_volume()
                ep.SetMute(1 if muted else 0, None)
                time.sleep(0.05)
                actual_mute = bool(ep.GetMute())
                cur = int(round(float(ep.GetMasterVolumeLevelScalar()) * 100.0))
        except Exception as e:
            return {
                "handled": True,
                "action": "mute_volume",
                "success": False,
                "speech_response": f"Could not toggle speaker mute, sir: {e}",
            }

        if actual_mute == muted:
            return {
                "handled": True,
                "action": "mute_volume",
                "success": True,
                "muted": actual_mute,
                "level": cur,
                "speech_response": "Speakers muted, sir." if actual_mute else f"Speakers unmuted at {cur} percent, sir.",
            }
        return {
            "handled": True,
            "action": "mute_volume",
            "success": False,
            "speech_response": "Failed to verify Windows speaker mute state change, sir.",
        }

    @staticmethod
    def get_process_audio_state(process_substrings: Tuple[str, ...] = ("chrome", "msedge", "brave", "firefox")) -> Dict[str, Any]:
        """
        Inspect Windows Core Audio per-app sessions for browsers.
        Returns {'found': bool, 'has_active_session': bool, 'max_peak': float}.
        Used to verify whether YouTube/browser is actually playing or paused.
        """
        try:
            with _com_scope():
                from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

                sessions = AudioUtilities.GetAllSessions()
                found = False
                has_active_state = False
                max_peak = 0.0
                for s in sessions:
                    try:
                        proc = s.Process
                        pname = (proc.name() or "").lower() if proc else ""
                        if not any(sub in pname for sub in process_substrings):
                            continue
                        found = True
                        # AudioSessionStateActive == 1, AudioSessionStateInactive == 0
                        if getattr(s, "State", 0) == 1:
                            has_active_state = True
                        try:
                            meter = s._ctl.QueryInterface(IAudioMeterInformation)
                            peak = float(meter.GetPeakValue())
                            if peak > max_peak:
                                max_peak = peak
                        except Exception:
                            pass
                    except Exception:
                        continue
                return {
                    "found": found,
                    "has_active_session": has_active_state,
                    "max_peak": max_peak,
                }
        except Exception as e:
            logger.debug(f"get_process_audio_state failed: {e}")
            return {"found": False, "has_active_session": False, "max_peak": 0.0}


volume_controller = VolumeController()
