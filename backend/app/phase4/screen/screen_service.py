"""
JARVIS Screen Intelligence Service v4.0
Captures screenshots on-demand, runs OCR, identifies active windows.
Only captures on explicit user request. Never stores permanently without permission.
"""

import os
import base64
import logging
import io
import sys
import time
import ctypes
import threading
from typing import Dict, Any, Optional
from datetime import datetime

logger = logging.getLogger("jarvis.screen")

# Safely attach desktop thread without leaking OpenDesktopW handles
try:
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
        if h_desk:
            try:
                user32.SetThreadDesktop(h_desk)
            finally:
                user32.CloseDesktop(h_desk)
except Exception:
    pass


class ScreenService:

    def __init__(self):
        self._capture_lock = threading.RLock()
        self._capture_seq: int = 0
        self._last_hwnd: int = 0
        self._last_hash: str = ""
        self._last_capture_ts: float = 0.0

    def _get_active_window_info(self) -> Dict[str, Any]:
        try:
            import win32gui
            import win32process
            import psutil
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd or not win32gui.IsWindow(hwnd):
                return {"hwnd": 0, "valid": False, "title": "Windows Desktop", "process": "explorer.exe", "pid": 0}
            is_visible = bool(win32gui.IsWindowVisible(hwnd))
            is_minimized = bool(win32gui.IsIconic(hwnd))
            rect = win32gui.GetWindowRect(hwnd)
            width = max(0, rect[2] - rect[0])
            height = max(0, rect[3] - rect[1])
            title = win32gui.GetWindowText(hwnd) or "Windows Desktop"
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc_name = "explorer.exe"
            try:
                proc = psutil.Process(pid)
                proc_name = proc.name()
            except Exception:
                pass
            return {
                "hwnd": int(hwnd),
                "valid": bool(is_visible and not is_minimized and width > 10 and height > 10),
                "title": title,
                "process": proc_name,
                "pid": pid,
                "rect": {"left": rect[0], "top": rect[1], "width": width, "height": height},
            }
        except Exception as e:
            logger.debug(f"Could not get active window: {e}")
            return {"hwnd": 0, "valid": False, "title": "Windows Desktop", "process": "explorer.exe", "pid": 0}

    @staticmethod
    def _grab_display_image():
        """Capture live display image safely across any Windows thread (FastAPI/AnyIO/worker/main)."""
        from PIL import Image, ImageGrab

        # 1. Primary: MSS Desktop Duplication / GDI (thread-safe across AnyIO/FastAPI worker threads)
        try:
            import mss
            with mss.MSS() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(mon)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as e_mss:
            logger.debug(f"MSS screen capture unavailable: {e_mss}")

        # 2. Fallback: Bind interactive WinSta0\Default on worker thread if needed, then ImageGrab
        try:
            return ImageGrab.grab(all_screens=True)
        except Exception:
            pass
        try:
            from ...automation.window_manager import ensure_default_desktop
            ensure_default_desktop()
            return ImageGrab.grab()
        except Exception as e_ig:
            logger.warning(f"ImageGrab failed: {e_ig}. Trying PyAutoGUI fallback.")
            import pyautogui
            return pyautogui.screenshot()

    def capture_screenshot(self) -> Dict[str, Any]:
        with self._capture_lock:
            win_before = self._get_active_window_info()
            img = None
            try:
                img = self._grab_display_image()
            except Exception as e2:
                logger.error(f"Screenshot capture failed on all engines: {e2}")

            win_after = self._get_active_window_info()
            win_info = win_after if win_after.get("hwnd") else win_before

            # Reject unavailable display buffer instead of sending synthetic fake placeholder frames
            if img is None:
                return {
                    "success": False,
                    "error": "Display buffer unavailable — refused synthetic placeholder frame.",
                    "active_window": win_info,
                    "speech_response": "I could not access the live desktop display buffer, sir.",
                }

            try:
                import hashlib
                import numpy as np
                from PIL import Image

                # Mandatory pixel variance check (rejects pure black/locked DWM frames)
                sample = img.resize((min(320, img.width), min(180, img.height)))
                arr = np.asarray(sample, dtype=np.float32)
                max_px = float(arr.max()) if arr.size else 0.0
                std_px = float(arr.std()) if arr.size else 0.0
                if max_px < 3.0 and std_px < 0.25:
                    logger.warning("[SCREEN_VISION] Captured black/empty display buffer; retrying once.")
                    time.sleep(0.12)
                    retry_img = self._grab_display_image()
                    if retry_img is not None:
                        img = retry_img

                buf = io.BytesIO()
                w, h = img.size
                if w > 1280:
                    img = img.resize((1280, int(h * 1280 / w)), Image.LANCZOS)
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(buf, format="JPEG", quality=75, optimize=True)
                raw_jpg = buf.getvalue()
                img_b64 = base64.b64encode(raw_jpg).decode("utf-8")
                ts = datetime.now().isoformat()
                digest = hashlib.sha256(raw_jpg).hexdigest()[:12]

                self._capture_seq += 1
                self._last_hwnd = int(win_info.get("hwnd") or 0)
                self._last_hash = digest
                self._last_capture_ts = time.time()

                hwnd_consistent = (win_before.get("hwnd") == win_after.get("hwnd"))
                logger.info(
                    f"[SCREEN_VISION] seq={self._capture_seq} {img.width}x{img.height} JPEG "
                    f"bytes={len(raw_jpg)} hwnd={win_info.get('hwnd')} valid={win_info.get('valid')} consistent={hwnd_consistent} "
                    f"hash={digest} active_window={win_info.get('title')!r} ({win_info.get('process')})"
                )
                return {
                    "success": True,
                    "image_b64": img_b64,
                    "mime_type": "image/jpeg",
                    "width": img.width,
                    "height": img.height,
                    "size_bytes": len(raw_jpg),
                    "hash": digest,
                    "capture_seq": self._capture_seq,
                    "hwnd_verified": bool(win_info.get("valid", False) and hwnd_consistent),
                    "active_window": win_info,
                    "timestamp": ts,
                    "speech_response": f"Screenshot captured. Active window: {win_info.get('title', 'Windows Desktop')}."
                }
            except Exception as e:
                logger.error(f"Screenshot encoding failed: {e}")
                return {"success": False, "error": str(e), "speech_response": f"Could not encode screen capture: {e}"}

    def extract_text_from_screen(self) -> Dict[str, Any]:
        try:
            from PIL import ImageGrab, Image
            try:
                img = ImageGrab.grab()
            except Exception:
                import pyautogui
                img = pyautogui.screenshot()
            w, h = img.size
            if w > 1280:
                img = img.resize((1280, int(h * 1280 / w)), Image.LANCZOS)
            text = ""
            method = "No OCR"
            try:
                from ...phase11.computer_agent import computer_agent

                ocr_res = computer_agent.extract_ocr_from_image(img)
                if ocr_res.get("success") and ocr_res.get("text"):
                    text = ocr_res["text"]
                    method = ocr_res.get("method", "RapidOCR (ONNX)")
            except Exception:
                pass
            if not text:
                try:
                    import pytesseract
                    text = pytesseract.image_to_string(img)
                    method = "OCR (Tesseract)"
                except Exception:
                    text = "[OCR extracted no readable text on screen]"
                    method = "RapidOCR (empty)"
            win_info = self._get_active_window_info()
            return {
                "success": True, "text": text, "method": method,
                "active_window": win_info,
                "speech_response": f"Screen text extracted using {method}."
            }
        except Exception as e:
            return {"success": False, "error": str(e), "speech_response": f"OCR failed: {e}"}

    def get_active_context(self) -> Dict[str, Any]:
        win_info = self._get_active_window_info()
        proc = win_info.get("process", "").lower()
        title = win_info.get("title", "")
        context_type = "generic"
        if any(b in proc for b in ["chrome", "msedge", "firefox", "brave"]):
            context_type = "browser"
        elif "whatsapp" in proc or "whatsapp" in title.lower():
            context_type = "whatsapp"
        elif "calc" in proc:
            context_type = "calculator"
        elif "code" in proc or "studio" in proc:
            context_type = "code_editor"
        elif "word" in proc or "winword" in proc:
            context_type = "document"
        elif "excel" in proc:
            context_type = "spreadsheet"
        return {
            "success": True,
            "active_window": win_info,
            "context_type": context_type,
            "speech_response": f"Active: {title} ({proc})"
        }

    def prepare_for_ai_analysis(self, question: str = "") -> Dict[str, Any]:
        cap = self.capture_screenshot()
        if not cap.get("success"):
            return cap
        win_info = cap.get("active_window", {})
        title = win_info.get("title", "Windows Desktop")
        proc = win_info.get("process", "unknown")

        # Gather current visible desktop window titles (clean factual OS context)
        visible_titles = []
        try:
            from ...automation.window_manager import window_manager
            for w in window_manager.list_windows():
                if w.title and w.rect.get("width", 0) > 120:
                    visible_titles.append(f"{w.title} ({w.process_name})")
        except Exception:
            pass

        default_q = "What do you see on this screen? Identify the active application and describe the visible content."
        win_ctx = (
            f"Active foreground window: {title} ({proc})."
            + (f" Visible desktop windows right now: {', '.join(visible_titles[:6])}." if visible_titles else "")
        )
        base_q = question.strip() if question.strip() else default_q
        prompt = f"{win_ctx}\nUser question: {base_q}"
        return {
            "success": True,
            "image_b64": cap["image_b64"],
            "mime_type": cap.get("mime_type", "image/jpeg"),
            "prompt": prompt,
            "active_window": win_info,
            "visible_windows": visible_titles[:8],
            "hash": cap.get("hash"),
            "capture_seq": cap.get("capture_seq"),
            "hwnd_verified": cap.get("hwnd_verified", False),
            "timestamp": cap.get("timestamp"),
            "width": cap.get("width"),
            "height": cap.get("height"),
            "speech_response": f"Analyzing your screen ({title}). Please hold on, sir."
        }


screen_service = ScreenService()
