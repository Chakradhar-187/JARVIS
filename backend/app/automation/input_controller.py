"""
JARVIS Universal Input Controller
Provides controlled, verified mouse and keyboard automation across the Windows desktop.
Verifies active target window before dispatching keystrokes and respects failsafes.
"""

from . import desktop_init
import time
from typing import Optional, Dict, Any, List
import pyautogui
from .window_manager import window_manager
from .clipboard_service import clipboard_service

# Safety defaults
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

class InputController:
    def __init__(self):
        pass

    def move_mouse(self, x: int, y: int, duration: float = 0.2) -> Dict[str, Any]:
        try:
            pyautogui.moveTo(x, y, duration=duration)
            return {"success": True, "position": {"x": x, "y": y}}
        except Exception as e:
            return {"success": False, "error": f"Mouse move failed: {str(e)}"}

    def click(
        self,
        x: Optional[int] = None,
        y: Optional[int] = None,
        button: str = "left",
        clicks: int = 1,
        target_window: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Performs single, double, or right mouse click with target window verification."""
        if target_window:
            focus_res = window_manager.focus_window(target_window)
            if not focus_res["success"]:
                return focus_res
            time.sleep(0.1)

        try:
            if x is not None and y is not None:
                pyautogui.click(x=x, y=y, clicks=clicks, button=button)
                cur_pos = {"x": x, "y": y}
            else:
                pyautogui.click(button=button, clicks=clicks)
                p = pyautogui.position()
                cur_pos = {"x": p.x, "y": p.y}

            return {
                "success": True,
                "button": button,
                "clicks": clicks,
                "position": cur_pos,
                "message": f"Dispatched {button} click ({clicks}x) at ({cur_pos['x']}, {cur_pos['y']})."
            }
        except Exception as e:
            return {"success": False, "error": f"Click failed: {str(e)}"}

    def double_click(self, x: Optional[int] = None, y: Optional[int] = None, target_window: Optional[str] = None) -> Dict[str, Any]:
        return self.click(x=x, y=y, button="left", clicks=2, target_window=target_window)

    def right_click(self, x: Optional[int] = None, y: Optional[int] = None, target_window: Optional[str] = None) -> Dict[str, Any]:
        return self.click(x=x, y=y, button="right", clicks=1, target_window=target_window)

    def scroll(self, clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> Dict[str, Any]:
        try:
            if x is not None and y is not None:
                pyautogui.moveTo(x, y)
            pyautogui.scroll(clicks)
            return {"success": True, "scroll_amount": clicks}
        except Exception as e:
            return {"success": False, "error": f"Scroll failed: {str(e)}"}

    def type_text(
        self,
        text: str,
        target_window: Optional[str] = None,
        use_clipboard_for_unicode: bool = True
    ) -> Dict[str, Any]:
        """
        Enters text into the focused or target window.
        Uses clipboard paste (Ctrl+V) for unicode and non-ASCII strings,
        ensuring fast and accurate character delivery without keyboard layout corruption.
        """
        if target_window:
            focus_res = window_manager.focus_window(target_window)
            if not focus_res["success"]:
                return focus_res
            time.sleep(0.1)

        active = window_manager.get_active_window()
        active_title = active.title if active else "Active Window"

        try:
            # Check if text contains non-ASCII characters or accented text
            has_unicode = any(ord(c) > 127 for c in text)

            if has_unicode or use_clipboard_for_unicode:
                old_clipboard = clipboard_service.get_text()
                clipboard_service.set_text(text)
                time.sleep(0.05)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.05)
                # Restore previous clipboard after a brief moment
                if old_clipboard:
                    clipboard_service.set_text(old_clipboard)
            else:
                pyautogui.write(text, interval=0.01)

            return {
                "success": True,
                "text_length": len(text),
                "target_window": active_title,
                "message": f"Successfully typed text into '{active_title}'."
            }
        except Exception as e:
            return {"success": False, "error": f"Typing failed: {str(e)}"}

    def press_key(self, key: str, target_window: Optional[str] = None) -> Dict[str, Any]:
        if target_window:
            focus_res = window_manager.focus_window(target_window)
            if not focus_res["success"]:
                return focus_res
            time.sleep(0.1)

        try:
            pyautogui.press(key.lower())
            return {"success": True, "key": key}
        except Exception as e:
            return {"success": False, "error": f"Key press '{key}' failed: {str(e)}"}

    def hotkey(self, keys: List[str], target_window: Optional[str] = None) -> Dict[str, Any]:
        """Executes a key combination like ['ctrl', 's'] or ['alt', 'tab']."""
        if target_window:
            focus_res = window_manager.focus_window(target_window)
            if not focus_res["success"]:
                return focus_res
            time.sleep(0.1)

        try:
            clean_keys = [k.lower().strip() for k in keys]
            pyautogui.hotkey(*clean_keys)
            return {
                "success": True,
                "hotkey": "+".join(clean_keys),
                "message": f"Dispatched shortcut combination: {'+'.join(clean_keys)}."
            }
        except Exception as e:
            return {"success": False, "error": f"Hotkey combination failed: {str(e)}"}

input_controller = InputController()
