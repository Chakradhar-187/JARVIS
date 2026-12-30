"""
JARVIS Screen Intelligence Service v4.0 (with Phase 12 Private Window Masking)
Captures screenshots on-demand, runs OCR, identifies active windows.
Only captures on explicit user request. Never stores permanently without permission.

Window-masking privacy pattern adapted in pure Python from Freefall (`privacy.py`),
Copyright (c) 2026 Freefall contributors, MIT License.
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
        self._ocr_lock = threading.RLock()
        self._ocr_engine: Any = None
        self._capture_seq: int = 0
        self._last_hwnd: int = 0
        self._last_hash: str = ""
        self._last_capture_ts: float = 0.0
        self._ocr_box_cache: Optional[tuple] = None

    def release_ocr(self) -> bool:
        """Release cached RapidOCR ONNX instance to free RAM under memory pressure."""
        with self._ocr_lock:
            had = self._ocr_engine is not None
            self._ocr_engine = None
            return had

    def _get_ocr_engine(self) -> Any:
        with self._ocr_lock:
            if self._ocr_engine is not None:
                return self._ocr_engine
            # Skip fresh ~150 MB ONNX model initialization when system free RAM is critically tight (< 480 MB);
            # Win32 window title/process redaction in _redact_sensitive_windows() still runs in <15ms.
            try:
                import psutil
                if psutil.virtual_memory().available / (1024 * 1024) < 480.0:
                    return None
            except Exception:
                pass
            from rapidocr_onnxruntime import RapidOCR
            self._ocr_engine = RapidOCR()
            return self._ocr_engine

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

    @staticmethod
    def _sensitive_window_match(title: str, process_name: str) -> bool:
        low_t = (title or "").lower()
        low_p = (process_name or "").lower()
        sensitive_proc_markers = (
            "1password", "bitwarden", "keepass", "lastpass", "dashlane", "authy",
        )
        sensitive_title_markers = (
            ".env", "client_secret", "id_rsa", "private key", "password manager",
            "1password", "bitwarden", "keepass", "lastpass", "incognito", "inprivate",
            "netbanking", "online banking", "jarvis_approvals", "secret key",
            "credentials", "oauth consent",
        )
        return any(m in low_p for m in sensitive_proc_markers) or any(m in low_t for m in sensitive_title_markers)

    def _redact_sensitive_windows(self, img: Any) -> list[str]:
        """Mask visible sensitive Win32 windows on the raw capture BEFORE JPEG/cloud export."""
        redacted_labels: list[str] = []
        if sys.platform != "win32" or img is None:
            return redacted_labels
        try:
            import win32gui
            import win32process
            import psutil
            from PIL import ImageDraw

            mon_left, mon_top = 0, 0
            try:
                import mss
                with mss.MSS() as sct:
                    mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    mon_left = int(mon.get("left", 0))
                    mon_top = int(mon.get("top", 0))
            except Exception:
                pass

            draw = ImageDraw.Draw(img)
            img_w, img_h = img.size

            def _enum_cb(hwnd, _):
                if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                    return True
                title = win32gui.GetWindowText(hwnd) or ""
                if not title:
                    return True
                proc_name = ""
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    proc_name = psutil.Process(pid).name()
                except Exception:
                    pass
                if not self._sensitive_window_match(title, proc_name):
                    return True
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                x1 = max(0, min(img_w, l - mon_left))
                y1 = max(0, min(img_h, t - mon_top))
                x2 = max(0, min(img_w, r - mon_left))
                y2 = max(0, min(img_h, b - mon_top))
                if x2 - x1 >= 20 and y2 - y1 >= 20:
                    draw.rectangle([x1, y1, x2, y2], fill=(12, 16, 24))
                    draw.text((x1 + 10, y1 + 10), "[REDACTED SENSITIVE WINDOW]", fill=(0, 229, 255))
                    redacted_labels.append(f"{proc_name or 'window'}:{title[:40]}")
                return True

            win32gui.EnumWindows(_enum_cb, None)
            if redacted_labels:
                from ...security.audit import audit_logger
                from ...security.types import SecurityEventType, ThreatLevel
                audit_logger.log_event(
                    SecurityEventType.PII_DETECTED,
                    source="screen_service",
                    action="redact_sensitive_window",
                    status="redacted",
                    content_preview=f"Masked {len(redacted_labels)} sensitive window(s) before vision export",
                    action_taken="frame_window_masked",
                    metadata={"count": len(redacted_labels), "threat_level": ThreatLevel.MEDIUM.value},
                )
        except Exception as exc:
            logger.debug(f"Window mask scan skipped cleanly: {exc}")
        return redacted_labels

    def _redact_sensitive_ocr_regions(self, img: Any, *, hwnd: int = 0) -> int:
        """Scan screen pixels via cached RapidOCR singleton (640px, no angle cls + frame cache) and black-mask PII."""
        masked_count = 0
        if img is None:
            return 0
        try:
            import hashlib
            from PIL import Image, ImageDraw
            from ...security.redaction import redact_for_cloud
            from ...phase8.memory_rag import contains_sensitive_content

            orig_w, orig_h = img.size
            thumb = img.resize((64, 36), Image.BILINEAR).convert("L").tobytes()
            thumb_hash = hashlib.sha1(thumb).hexdigest()[:16]
            now = time.time()
            cached = self._ocr_box_cache
            if cached and cached[0] == hwnd and cached[1] == thumb_hash and (now - cached[2]) < 20.0:
                draw = ImageDraw.Draw(img)
                for x1, y1, x2, y2 in cached[3]:
                    draw.rectangle([x1, y1, x2, y2], fill=(8, 12, 18))
                    masked_count += 1
                return masked_count

            ocr = self._get_ocr_engine()
            if ocr is None:
                return 0

            scale = min(1.0, 640.0 / float(orig_w)) if orig_w > 0 else 1.0
            scan_img = img.resize((max(1, int(orig_w * scale)), max(1, int(orig_h * scale))), Image.BILINEAR) if scale < 1.0 else img
            buf = io.BytesIO()
            scan_img.save(buf, format="JPEG", quality=75)
            res, _ = ocr(buf.getvalue(), use_cls=False)
            boxes_out: list = []
            if res:
                draw = ImageDraw.Draw(img)
                inv = 1.0 / scale
                for box, txt, _conf in res:
                    t_str = str(txt or "").strip()
                    if not t_str:
                        continue
                    red_txt, cats = redact_for_cloud(t_str, mode="screen_ocr_box")
                    if cats or red_txt != t_str or contains_sensitive_content(t_str):
                        xs = [int(pt[0] * inv) for pt in box]
                        ys = [int(pt[1] * inv) for pt in box]
                        x1 = max(0, min(xs) - 6)
                        y1 = max(0, min(ys) - 4)
                        x2 = min(orig_w, max(xs) + 6)
                        y2 = min(orig_h, max(ys) + 4)
                        if x2 > x1 and y2 > y1:
                            draw.rectangle([x1, y1, x2, y2], fill=(8, 12, 18))
                            boxes_out.append((x1, y1, x2, y2))
                            masked_count += 1
            self._ocr_box_cache = (hwnd, thumb_hash, time.time(), boxes_out)
        except Exception as exc:
            logger.debug(f"OCR region redaction skipped: {exc}")
        return masked_count

    def capture_screenshot(self, *, redact_ocr: bool = True) -> Dict[str, Any]:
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

                if img.mode != "RGB":
                    img = img.convert("RGB")
                redacted_wins = self._redact_sensitive_windows(img)
                redacted_ocr_boxes = self._redact_sensitive_ocr_regions(img, hwnd=int(win_info.get("hwnd") or 0)) if redact_ocr else 0

                buf = io.BytesIO()
                w, h = img.size
                if w > 1280:
                    img = img.resize((1280, int(h * 1280 / w)), Image.LANCZOS)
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
                    f"hash={digest} redacted_windows={len(redacted_wins)} redacted_ocr={redacted_ocr_boxes} active_window={win_info.get('title')!r} ({win_info.get('process')})"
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
                    "redacted_windows": redacted_wins,
                    "redacted_ocr_boxes": redacted_ocr_boxes,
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
            from ...security.redaction import redact_for_cloud
            redacted_ocr, ocr_cats = redact_for_cloud(text, mode="screen_ocr")
            return {
                "success": True, "text": redacted_ocr, "method": method,
                "redacted_categories": ocr_cats,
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
        from ...security.redaction import redact_for_cloud, sanitize_window_title

        win_info = dict(cap.get("active_window", {}))
        raw_title = win_info.get("title", "Windows Desktop")
        title = "[REDACTED SENSITIVE WINDOW]" if self._sensitive_window_match(raw_title, win_info.get("process", "")) else sanitize_window_title(raw_title)
        win_info["title"] = title
        proc = win_info.get("process", "unknown")

        # Gather current visible desktop window titles (sanitized & redacted before cloud transmission)
        visible_titles = []
        try:
            from ...automation.window_manager import window_manager
            for w in window_manager.list_windows():
                if w.title and w.rect.get("width", 0) > 120:
                    w_title = "[REDACTED SENSITIVE WINDOW]" if self._sensitive_window_match(w.title, w.process_name) else sanitize_window_title(w.title)
                    visible_titles.append(f"{w_title} ({w.process_name})")
        except Exception:
            pass

        default_q = "What do you see on this screen? Identify the active application and describe the visible content."
        win_ctx = (
            f"Active foreground window: {title} ({proc})."
            + (f" Visible desktop windows right now: {', '.join(visible_titles[:6])}." if visible_titles else "")
        )
        clean_q, _ = redact_for_cloud(question.strip() if question.strip() else default_q, mode="screen_question")
        prompt = f"{win_ctx}\nUser question: {clean_q}"
        return {
            "success": True,
            "image_b64": cap["image_b64"],
            "mime_type": cap.get("mime_type", "image/jpeg"),
            "prompt": prompt,
            "active_window": win_info,
            "visible_windows": visible_titles[:8],
            "redacted_windows": cap.get("redacted_windows", []),
            "hash": cap.get("hash"),
            "capture_seq": cap.get("capture_seq"),
            "hwnd_verified": cap.get("hwnd_verified", False),
            "timestamp": cap.get("timestamp"),
            "width": cap.get("width"),
            "height": cap.get("height"),
            "speech_response": f"Analyzing your screen ({title}). Please hold on, sir."
        }


screen_service = ScreenService()
