"""
JARVIS Windows Screen Brightness Controller
Uses screen_brightness_control (WMI / DDC-CI) and reads back hardware level
strictly after every change so JARVIS never reports a fake brightness change.
"""

import time
import logging
from typing import Dict, Any, Optional

logger = logging.getLogger("jarvis.brightness")


class BrightnessController:

    @staticmethod
    def get_brightness() -> Optional[int]:
        try:
            import screen_brightness_control as sbc
            vals = sbc.get_brightness(display=0)
            if isinstance(vals, list) and vals:
                return int(vals[0])
            if isinstance(vals, (int, float)):
                return int(vals)
        except Exception as e:
            logger.debug(f"sbc.get_brightness failed: {e}")

        # Fallback: WMI CurrentBrightness query
        try:
            import wmi
            c = wmi.WMI(namespace="wmi")
            monitors = c.WmiMonitorBrightness()
            if monitors:
                return int(monitors[0].CurrentBrightness)
        except Exception as e:
            logger.debug(f"WMI get_brightness failed: {e}")
        return None

    def set_brightness(self, level: int) -> Dict[str, Any]:
        try:
            raw_val = int(round(float(level)))
        except (TypeError, ValueError):
            return {
                "handled": True,
                "action": "set_brightness",
                "success": False,
                "speech_response": "Please specify a valid brightness percentage between 0 and 100, sir.",
            }
        if raw_val < 0 or raw_val > 100:
            return {
                "handled": True,
                "action": "set_brightness",
                "success": False,
                "speech_response": f"Brightness must be between 0 and 100 percent, sir ({raw_val}% is out of range).",
            }

        target = raw_val
        err_msg = ""

        # 1. Primary: Direct WMI WmiMonitorBrightnessMethods (exact 0..100 integer control on laptop panels)
        wmi_applied = False
        try:
            import wmi
            c = wmi.WMI(namespace="wmi")
            methods = c.WmiMonitorBrightnessMethods()
            monitors = c.WmiMonitorBrightness()
            if methods and monitors:
                supported = list(getattr(monitors[0], "Level", []) or [])
                snap = min(supported, key=lambda x: abs(int(x) - target)) if supported else target
                methods[0].WmiSetBrightness(int(snap), 0)
                time.sleep(0.18)
                wmi_applied = True
        except Exception as e_wmi:
            err_msg = f"WMI: {e_wmi}"
            logger.debug(f"Direct WMI set_brightness unavailable ({e_wmi}); trying sbc.")

        # 2. Fallback (or confirm via sbc if WMI did not exist, e.g., DDC/CI external monitor)
        if not wmi_applied:
            try:
                import screen_brightness_control as sbc
                sbc.set_brightness(target, display=0)
                time.sleep(0.18)
                err_msg = ""
            except Exception as e_sbc:
                err_msg = f"{err_msg} | sbc: {e_sbc}".strip(" |")
                logger.warning(f"sbc.set_brightness failed: {e_sbc}")

        actual = self.get_brightness()
        tol = 1 if wmi_applied else 3
        if actual is not None and abs(actual - target) <= tol:
            logger.info(f"[BRIGHTNESS] Verified hardware brightness={actual}% (target={target}%).")
            return {
                "handled": True,
                "action": "set_brightness",
                "success": True,
                "level": actual,
                "speech_response": f"Screen brightness set to {actual} percent, sir.",
            }

        reason = err_msg or f"Hardware still reports {actual}% instead of {target}%."
        logger.warning(f"[BRIGHTNESS] Failed to verify change to {target}%: {reason}")
        return {
            "handled": True,
            "action": "set_brightness",
            "success": False,
            "level": actual,
            "error": reason,
            "speech_response": (
                f"I could not change your display brightness to {target} percent, sir. "
                + (
                    f"The monitor reports {actual}%." if actual is not None
                    else "Your current display does not expose hardware brightness control."
                )
            ),
        }

    def adjust_brightness(self, delta: int) -> Dict[str, Any]:
        cur = self.get_brightness()
        if cur is None:
            return {
                "handled": True,
                "action": "adjust_brightness",
                "success": False,
                "speech_response": "I could not read the current monitor brightness level, sir.",
            }
        return self.set_brightness(cur + int(delta))


brightness_controller = BrightnessController()
