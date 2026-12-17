"""
JARVIS Windows UI Automation Service
Provides accessible, semantic desktop interaction via Microsoft UI Automation (UIA) and pywinauto.
Prefers UI Automation element selectors over fixed coordinates.
Verifies target window state and respects password and secure fields.
"""

from . import desktop_init
import time
from typing import List, Dict, Optional, Any
from pywinauto import Desktop
from .window_manager import ensure_default_desktop, window_manager

class WindowsUIAutomation:
    def __init__(self):
        pass

    def inspect_active_window(self, max_depth: int = 3) -> Dict[str, Any]:
        """Inspects accessible controls in the currently active window."""
        ensure_default_desktop()
        active = window_manager.get_active_window()
        if not active:
            return {"success": False, "error": "No active window detected."}

        return self.inspect_window(active.hwnd, max_depth=max_depth)

    def inspect_window(self, hwnd: int, max_depth: int = 3) -> Dict[str, Any]:
        """Extracts accessible UI element tree for a specific window handle."""
        ensure_default_desktop()
        try:
            d = Desktop(backend="uia")
            w = d.window(handle=hwnd)
            elements = []

            def crawl(elem, depth):
                if depth > max_depth:
                    return
                try:
                    for child in elem.children():
                        text = child.window_text().strip()
                        c_type = child.friendly_class_name()
                        rect = child.rectangle()
                        is_pwd = getattr(child.element_info, "is_password", False)

                        elem_info = {
                            "name": text,
                            "type": c_type,
                            "class": child.class_name(),
                            "rect": {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom},
                            "is_password": is_pwd,
                            "enabled": child.is_enabled(),
                            "visible": child.is_visible(),
                        }
                        if text or c_type in ["Button", "Edit", "MenuItem", "TabItem", "CheckBox"]:
                            elements.append(elem_info)
                        crawl(child, depth + 1)
                except Exception:
                    pass

            crawl(w, 1)
            return {
                "success": True,
                "hwnd": hwnd,
                "window_title": w.window_text(),
                "total_elements": len(elements),
                "elements": elements[:50]  # Return top 50 interactive elements
            }
        except Exception as e:
            return {"success": False, "error": f"UI inspection failed: {str(e)}"}

    def click_element(self, query: str, control_type: Optional[str] = None, target_window: Optional[str] = None) -> Dict[str, Any]:
        """
        Clicks a UI Automation element by its accessible Name, AutomationId, or text.
        Verifies target window before clicking.
        """
        ensure_default_desktop()

        # 1. Target window verification
        if target_window:
            matches = window_manager.find_windows(target_window)
            if not matches:
                return {"success": False, "error": f"Target window '{target_window}' is not running."}
            target_hwnd = matches[0].hwnd
            window_manager.focus_window(target_hwnd)
        else:
            active = window_manager.get_active_window()
            if not active:
                return {"success": False, "error": "No target window specified and no active window detected."}
            target_hwnd = active.hwnd

        try:
            d = Desktop(backend="uia")
            w = d.window(handle=target_hwnd)
            q_lower = query.lower().strip()

            target_child = None
            for child in w.descendants():
                try:
                    name = child.window_text().strip().lower()
                    c_type = child.friendly_class_name().lower()

                    if control_type and control_type.lower() not in c_type:
                        continue

                    if q_lower == name or q_lower in name:
                        target_child = child
                        break
                except Exception:
                    continue

            if not target_child:
                return {
                    "success": False,
                    "error": f"Could not find accessible control matching '{query}' in window '{w.window_text()}'."
                }

            # Click using UIA click_input
            rect = target_child.rectangle()
            target_child.click_input()
            return {
                "success": True,
                "name": target_child.window_text(),
                "type": target_child.friendly_class_name(),
                "rect": {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom},
                "message": f"Successfully clicked '{target_child.window_text()}' ({target_child.friendly_class_name()})."
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to click element: {str(e)}"}

    def set_text(self, text: str, control_query: Optional[str] = None, target_window: Optional[str] = None) -> Dict[str, Any]:
        """
        Enters text into an accessible Edit/Input control.
        Checks for password fields to respect user security.
        """
        ensure_default_desktop()

        if target_window:
            matches = window_manager.find_windows(target_window)
            if not matches:
                return {"success": False, "error": f"Target window '{target_window}' is not running."}
            target_hwnd = matches[0].hwnd
            window_manager.focus_window(target_hwnd)
        else:
            active = window_manager.get_active_window()
            if not active:
                return {"success": False, "error": "No target window active."}
            target_hwnd = active.hwnd

        try:
            d = Desktop(backend="uia")
            w = d.window(handle=target_hwnd)

            target_edit = None
            if control_query:
                q_lower = control_query.lower()
                for child in w.descendants(control_type="Edit"):
                    try:
                        name = child.window_text().lower()
                        if q_lower in name:
                            target_edit = child
                            break
                    except Exception:
                        continue
            else:
                edits = w.descendants(control_type="Edit")
                if edits:
                    target_edit = edits[0]

            if not target_edit:
                # If no specific edit control found, type directly into focused window
                w.type_keys(text, with_spaces=True)
                return {
                    "success": True,
                    "message": f"Typed text into active window '{w.window_text()}'."
                }

            # Security check: password field protection
            if getattr(target_edit.element_info, "is_password", False):
                return {
                    "success": False,
                    "error": "Target field is identified as a secure password field. Automated entry blocked for user security."
                }

            target_edit.set_text(text)
            return {
                "success": True,
                "message": f"Successfully set text in control '{target_edit.window_text()}'."
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to set text: {str(e)}"}

windows_ui_automation = WindowsUIAutomation()
