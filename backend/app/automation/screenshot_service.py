"""
JARVIS Screenshot Service
On-demand desktop and window snapshot service.
Adheres strictly to user privacy rules: NO continuous monitoring or recording.
"""

from . import desktop_init
import os
import io
import base64
import time
from typing import Optional, Dict, Any
from PIL import Image, ImageGrab
from .window_manager import window_manager, ensure_default_desktop

class ScreenshotService:
    def __init__(self):
        pass

    def capture(
        self,
        target_window: Optional[str] = None,
        save_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Captures a single on-demand screenshot of either the full desktop or a specific target window.
        """
        try:
            bbox = None
            window_title = "Full Desktop"

            if target_window:
                matches = window_manager.find_windows(target_window)
                if matches:
                    win = matches[0]
                    window_manager.focus_window(win.hwnd)
                    time.sleep(0.1)
                    r = win.rect
                    if r["width"] > 0 and r["height"] > 0:
                        bbox = (r["left"], r["top"], r["right"], r["bottom"])
                        window_title = win.title

            img = None
            try:
                import mss
                with mss.MSS() as sct:
                    if bbox:
                        region = {
                            "left": int(bbox[0]),
                            "top": int(bbox[1]),
                            "width": max(1, int(bbox[2] - bbox[0])),
                            "height": max(1, int(bbox[3] - bbox[1])),
                        }
                    else:
                        region = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    raw = sct.grab(region)
                    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception:
                try:
                    img = ImageGrab.grab(bbox=bbox, all_screens=True)
                except Exception:
                    ensure_default_desktop()
                    img = ImageGrab.grab(bbox=bbox)

            # Export to base64 for API / Vision analysis
            buffer = io.BytesIO()
            img.save(buffer, format="PNG")
            img_bytes = buffer.getvalue()
            b64_str = base64.b64encode(img_bytes).decode("utf-8")

            saved_file = None
            if save_path:
                os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
                img.save(save_path, format="PNG")
                saved_file = save_path

            return {
                "success": True,
                "target": window_title,
                "width": img.width,
                "height": img.height,
                "size_bytes": len(img_bytes),
                "base64": b64_str,
                "saved_path": saved_file,
                "message": f"Successfully captured {img.width}x{img.height} screenshot of '{window_title}'."
            }
        except Exception as e:
            return {"success": False, "error": f"Screenshot capture failed: {str(e)}"}

screenshot_service = ScreenshotService()
