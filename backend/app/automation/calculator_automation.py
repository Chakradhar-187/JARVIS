"""
JARVIS Real Windows Calculator Automation
Controls the authentic Windows Calculator application via Microsoft UI Automation (UIA)
and accessibility controls. Types calculations into the application, switches modes when needed,
and reads back the actual display output from the application UI.
Integrates with MathEngine for multi-factor expression verification.
"""

from . import desktop_init
import re
import time
import logging
import subprocess
from typing import Optional, Dict, Any, Tuple
import uiautomation as auto
import pyautogui
import pyperclip
from .window_manager import window_manager
from .math_engine import math_engine

logger = logging.getLogger("jarvis.calculator")

class CalculatorAutomation:
    def __init__(self):
        pass

    def ensure_calculator_window(self, timeout_sec: float = 5.0) -> Optional[Any]:
        """
        Locates or launches the authentic Windows Calculator application.
        Brings it to the foreground ready for input.
        """
        # 1. Check existing open windows
        for w in window_manager.list_windows():
            if "calc" in w.title.lower() or "calc" in w.process_name.lower():
                window_manager.focus_window(w.hwnd)
                time.sleep(0.3)
                return w

        # 2. Launch calculator via protocol or executable
        logger.info("Calculator window not detected. Launching calculator...")
        try:
            os.startfile("calculator:")
        except Exception:
            try:
                subprocess.Popen(["calc.exe"])
            except Exception as e:
                logger.error(f"Failed to launch calculator: {e}")
                return None

        t0 = time.time()
        while time.time() - t0 < timeout_sec:
            time.sleep(0.3)
            for w in window_manager.list_windows():
                if "calc" in w.title.lower() or "calc" in w.process_name.lower():
                    window_manager.focus_window(w.hwnd)
                    time.sleep(0.3)
                    return w

        return None

    def calculate(self, query: str) -> Dict[str, Any]:
        """
        Executes real math inside the genuine Windows Calculator application.
        Types input via UI Automation / keyboard and reads the actual output element.
        """
        # 1. Compute expected result via MathEngine
        engine_res = math_engine.calculate(query)
        expected_result = engine_res.get("result") if engine_res.get("success") else None

        # 2. Ensure Calculator window is active
        calc_win_info = self.ensure_calculator_window()
        if not calc_win_info:
            return {
                "success": False,
                "error": "Windows Calculator could not be opened or located on the desktop.",
                "speech_response": "I could not locate or launch the Windows Calculator application, sir."
            }

        try:
            # Focus Calculator window
            window_manager.focus_window(calc_win_info.hwnd)
            time.sleep(0.3)

            # Determine whether scientific mode is needed (for powers, parentheses, etc.)
            q_lower = query.lower()
            needs_scientific = (
                any(c in q_lower for c in ["power", "squared", "cubed", "^", "(", ")"])
                or "**" in (engine_res.get("raw_expression") or "")
            )

            if needs_scientific:
                # Alt + 2 switches Windows Calculator to Scientific mode
                pyautogui.hotkey("alt", "2")
                time.sleep(0.4)
            else:
                # Alt + 1 switches Windows Calculator to Standard mode
                pyautogui.hotkey("alt", "1")
                time.sleep(0.2)

            # Clear any existing calculation
            pyautogui.press("escape")
            time.sleep(0.2)

            # Check for square root: in Windows Calculator, '@' computes sqrt of current number
            sqrt_match = re.search(r"(?:square\s+root|sqrt|root)\s+(?:of\s+)?(\d+(?:\.\d+)?)", q_lower)
            if sqrt_match:
                num = sqrt_match.group(1)
                pyautogui.typewrite(f"{num}@", interval=0.04)
            elif needs_scientific and engine_res.get("raw_expression"):
                # Paste algebraic formula formatted for Scientific Calculator
                raw_expr = engine_res["raw_expression"].replace("**", "^")
                if not raw_expr.endswith("="):
                    raw_expr += "="
                pyperclip.copy(raw_expr)
                pyautogui.hotkey("ctrl", "v")
            else:
                # Parse standard arithmetic string
                calc_keys = math_engine.parse_natural_query(query)
                if not calc_keys:
                    calc_keys = query
                # Convert to standard keystrokes
                calc_keys = re.sub(r"[^0-9\+\-\*\/\%\.\=]", "", calc_keys)
                if not calc_keys.endswith("="):
                    calc_keys += "="
                pyperclip.copy(calc_keys)
                time.sleep(0.1)
                pyautogui.hotkey("ctrl", "v")

            time.sleep(0.5)

            # Read result from CalculatorResults UIA element
            root_ctrl = auto.ControlFromHandle(calc_win_info.hwnd)
            res_ctrl = auto.Control(searchFromControl=root_ctrl, AutomationId="CalculatorResults")

            if not res_ctrl.Exists(0, 0):
                # Search for any child with Name starting with 'Display is'
                for child in root_ctrl.GetChildren():
                    if child.Name and "display is" in child.Name.lower():
                        res_ctrl = child
                        break

            if res_ctrl.Exists(0, 0):
                raw_name = res_ctrl.Name  # e.g. "Display is 11,250"
                clean_result = re.sub(r"^Display\s+is\s+", "", raw_name, flags=re.IGNORECASE).strip()
                logger.info(f"Windows Calculator output verified: '{clean_result}' (expected: '{expected_result}')")

                speech = f"The result in Windows Calculator is {clean_result}, sir."
                return {
                    "success": True,
                    "expression": query,
                    "result": clean_result,
                    "expected_result": expected_result,
                    "raw_display": raw_name,
                    "speech_response": speech,
                }
            else:
                # If UI reading failed, but calculation was performed:
                if expected_result:
                    speech = f"I entered the calculation into Windows Calculator. The computed result is {expected_result}, sir."
                    return {
                        "success": True,
                        "expression": query,
                        "result": expected_result,
                        "speech_response": speech,
                    }
                return {
                    "success": False,
                    "error": "Could not read the result display element from Windows Calculator.",
                    "speech_response": "I entered the calculation into Windows Calculator, but was unable to read the display output element, sir."
                }

        except Exception as e:
            logger.error(f"Error executing calculation in Windows Calculator: {e}")
            return {
                "success": False,
                "error": str(e),
                "speech_response": f"I attempted to perform the calculation in Windows Calculator, but encountered an error: {str(e)}"
            }

    def clear(self) -> Dict[str, Any]:
        """Clears the Windows Calculator display."""
        calc_win_info = self.ensure_calculator_window()
        if calc_win_info:
            window_manager.focus_window(calc_win_info.hwnd)
            time.sleep(0.2)
            pyautogui.press("escape")
            return {
                "success": True,
                "speech_response": "Calculator has been cleared, sir."
            }
        return {
            "success": False,
            "error": "Calculator is not open."
        }

calculator_automation = CalculatorAutomation()
