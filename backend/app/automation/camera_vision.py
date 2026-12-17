"""
JARVIS Live Camera / Vision Recognition Service
Captures a fresh live frame from the system webcam (trying CAP_MSMF & CAP_DSHOW,
verifying non-empty pixel variance), or uses a freshly supplied browser frame,
and sends it directly to Gemini Vision API with timestamped anti-hallucination grounding.
"""

import os
import io
import time
import base64
import hashlib
import logging
import threading
from datetime import datetime
from typing import Dict, Any, Optional, Tuple

logger = logging.getLogger("jarvis.camera")

VISION_MODEL_CASCADE = [
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
]


class CameraVisionService:
    def __init__(self):
        self._gemini_client = None
        self._client_ready: Optional[bool] = None
        self._camera_index: int = 0
        self._last_capture_meta: Dict[str, Any] = {}
        self._capture_lock = threading.RLock()

    def _validate_frame_buffer(
        self, raw_bytes: bytes, source: str = "webcam"
    ) -> Tuple[bool, Dict[str, Any], str]:
        """
        Mandatory frame-buffer validation prior to Gemini Vision payload transmission:
        verifies minimum size, decodable raster image, dimensions, pixel variance, and digest.
        """
        if not raw_bytes or len(raw_bytes) < 1024:
            return False, {}, f"Frame payload too small ({len(raw_bytes) if raw_bytes else 0} bytes)."

        try:
            import numpy as np
            arr_bgr = None
            w = h = 0
            try:
                import cv2
                buf = np.frombuffer(raw_bytes, dtype=np.uint8)
                arr_bgr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
                if arr_bgr is not None:
                    h, w = arr_bgr.shape[:2]
            except Exception:
                arr_bgr = None

            if arr_bgr is None:
                from PIL import Image
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    im_rgb = im.convert("RGB")
                    w, h = im_rgb.size
                    arr_bgr = np.asarray(im_rgb, dtype=np.uint8)

            if w < 160 or h < 120:
                return False, {}, f"Invalid frame dimensions ({w}x{h})."

            mean_val = float(arr_bgr.mean())
            std_val = float(arr_bgr.std())
            max_val = int(arr_bgr.max())
            if max_val < 6 or std_val < 1.0:
                return (
                    False,
                    {"width": w, "height": h, "mean_brightness": mean_val, "std_dev": std_val, "max_pixel": max_val},
                    f"Frame buffer is black/uniform (std={std_val:.2f}, max={max_val}).",
                )

            meta = {
                "backend": source,
                "width": int(w),
                "height": int(h),
                "bytes": len(raw_bytes),
                "mean_brightness": round(mean_val, 2),
                "std_dev": round(std_val, 2),
                "max_pixel": max_val,
                "sha256": hashlib.sha256(raw_bytes).hexdigest()[:12],
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
            return True, meta, "ok"
        except Exception as e:
            return False, {}, f"Frame buffer decode error: {e}"

    def _ensure_gemini(self) -> bool:
        if self._client_ready and self._gemini_client is not None:
            return True
        try:
            from google import genai  # type: ignore
            from google.genai import types as genai_types  # type: ignore
            api_key = os.environ.get("GEMINI_API_KEY", "")
            if not api_key:
                try:
                    from ..config import settings
                    api_key = getattr(settings, "GEMINI_API_KEY", "")
                except Exception:
                    pass
            if not api_key:
                logger.warning("GEMINI_API_KEY not set — camera vision unavailable.")
                self._client_ready = False
                return False
            self._gemini_client = genai.Client(
                api_key=api_key,
                http_options=genai_types.HttpOptions(
                    timeout=40000,
                    retry_options=genai_types.HttpRetryOptions(attempts=1),
                ),
            )
            self._client_ready = True
            return True
        except Exception as e:
            logger.error(f"Gemini init failed: {e}")
            self._client_ready = False
            return False

    def _capture_frame(self) -> Optional[bytes]:
        """
        Captures a live frame from the webcam.
        Tries CAP_MSMF first (reliable real pixels on Windows 11), then CAP_DSHOW, across indices 0 and 1.
        Rejects dead all-zero frames and logs exact pixel diagnostics & timestamp.
        """
        try:
            import cv2
            import numpy as np

            attempts = [
                ("CAP_MSMF(0)", 0, cv2.CAP_MSMF),
                ("CAP_DSHOW(0)", 0, cv2.CAP_DSHOW),
                ("CAP_MSMF(1)", 1, cv2.CAP_MSMF),
                ("CAP_DSHOW(1)", 1, cv2.CAP_DSHOW),
                ("CAP_ANY(0)", 0, cv2.CAP_ANY),
            ]

            best_jpg: Optional[bytes] = None
            best_meta: Dict[str, Any] = {}

            for label, idx, backend in attempts:
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, backend)
                    if not cap or not cap.isOpened():
                        continue

                    try:
                        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.75)
                        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                    except Exception:
                        pass

                    # Warmup frames so camera auto-exposure adjusts properly
                    frame = None
                    for _ in range(25):
                        ret, f = cap.read()
                        if ret and f is not None:
                            frame = f
                        time.sleep(0.035)

                    ret, f_final = cap.read()
                    if ret and f_final is not None:
                        frame = f_final
                finally:
                    if cap is not None:
                        cap.release()

                if frame is None:
                    continue

                h, w = frame.shape[:2]
                if w > 1280:
                    new_h = max(120, int(h * 1280 / w))
                    frame = cv2.resize(frame, (1280, new_h), interpolation=cv2.INTER_AREA)
                    h, w = frame.shape[:2]
                mean_val = float(frame.mean())
                std_val = float(frame.std())
                max_val = int(frame.max())

                # Completely dead/zero frame (e.g. CAP_DSHOW black lock)
                if max_val < 3 or std_val < 0.25:
                    logger.warning(
                        f"[CAMERA_VISION] Rejecting dead frame from {label}: shape={w}x{h}, mean={mean_val:.2f}, std={std_val:.2f}, max={max_val}"
                    )
                    continue

                ret2, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
                if not ret2:
                    continue

                jpg_bytes = buf.tobytes()
                ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                meta = {
                    "backend": label,
                    "width": w,
                    "height": h,
                    "bytes": len(jpg_bytes),
                    "mean_brightness": round(mean_val, 2),
                    "std_dev": round(std_val, 2),
                    "max_pixel": max_val,
                    "timestamp": ts,
                }
                logger.info(f"[CAMERA_VISION] Captured live webcam frame: {meta}")
                best_jpg = jpg_bytes
                best_meta = meta
                break

            if best_jpg is not None:
                self._last_capture_meta = best_meta
                return best_jpg

            logger.error("[CAMERA_VISION] All camera capture attempts returned None or dead frames.")
            return None
        except Exception as e:
            logger.error(f"[CAMERA_VISION] Frame capture failed: {e}")
            return None

    def _resolve_live_frame(self, frontend_frame_b64: Optional[str] = None) -> Tuple[Optional[bytes], Dict[str, Any]]:
        """
        Obtains a strictly validated live webcam JPEG frame under synchronous capture lock.
        Rejects corrupt or blank frontend frames and falls back to backend OpenCV hardware capture.
        """
        with self._capture_lock:
            if frontend_frame_b64:
                try:
                    raw = base64.b64decode(frontend_frame_b64)
                    valid, meta, reason = self._validate_frame_buffer(raw, source="frontend_webrtc")
                    if valid:
                        logger.info(f"[CAMERA_VISION] Validated frontend live camera frame: {meta}")
                        self._last_capture_meta = meta
                        return raw, meta
                    logger.warning(f"[CAMERA_VISION] Rejected frontend frame buffer ({reason}); falling back to hardware capture.")
                except Exception as e:
                    logger.warning(f"[CAMERA_VISION] Invalid frontend frame b64: {e}")

            frame = self._capture_frame()
            if frame is not None:
                valid, meta, reason = self._validate_frame_buffer(frame, source=self._last_capture_meta.get("backend", "opencv"))
                if valid:
                    self._last_capture_meta = meta
                    return frame, meta
                logger.warning(f"[CAMERA_VISION] Hardware frame failed buffer validation: {reason}")

            return None, {}

    def _ask_gemini_vision(self, image_bytes: bytes, question: str, meta: Optional[Dict[str, Any]] = None) -> str:
        """Sends validated live camera JPEG + localized object/brand prompt to Gemini Vision."""
        if not self._ensure_gemini() or self._gemini_client is None:
            return "Vision AI is not available right now, sir. Please check the Gemini API key."

        # Final mandatory pre-transmission frame buffer verification
        ok_buf, verified_meta, reason = self._validate_frame_buffer(
            image_bytes, source=(meta or {}).get("backend", "camera")
        )
        if not ok_buf:
            logger.error(f"[CAMERA_VISION] Blocked unvalidated frame from Gemini Vision: {reason}")
            return "I could not validate a clear live camera image frame, sir. Please ensure the camera lens is uncovered and lit."
        meta = {**(meta or {}), **verified_meta}

        from google.genai import types as genai_types  # type: ignore
        from ..config import settings
        from ..services.gemini_service import get_ordered_models, demote_model
        from ..services.ai_failover import ai_failover

        ts = meta.get("timestamp") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        res_info = (
            f"{meta.get('width', '?')}x{meta.get('height', '?')}"
            if meta.get("width")
            else f"{len(image_bytes)} bytes"
        )
        bright_note = ""
        if meta.get("mean_brightness", 50) < 25:
            bright_note = " Note: ambient room lighting is currently quite dim/dark; still describe any shapes, silhouettes, skin tones, or light sources you can see, and mention if the room is dark."

        grounded_q = (
            f"[LIVE WEBCAM FRAME CAPTURED AT {ts} | {res_info} | {len(image_bytes)} bytes | hash={meta.get('sha256', '')}]\n"
            "You are J.A.R.V.I.S. looking through the user's live webcam right now. "
            "Answer ONLY based on what is actually visible in THIS attached image frame.\n"
            "CRITICAL VISION RULES:\n"
            "1. Locate and identify any person, hand, or object held up and specify WHERE it appears in the frame (e.g., center, foreground right/left, held in hand).\n"
            "2. Carefully inspect labels, logos, wrappers, packaging, and printed text: EXPLICITLY read and state the brand name, company name, and product name whenever visible.\n"
            "3. Never fabricate or extrapolate unseen brands or text; if partially obscured, state clearly what is legible vs blurred.\n"
            "4. Never claim you lack camera access if an image is attached; if extremely dark/covered, state clearly that the lens/lighting is too dark.\n"
            f"{bright_note}\n\n"
            f"User request: {question}"
        )

        candidates = get_ordered_models(settings.GEMINI_MODEL)

        img_part = genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")
        text_part = genai_types.Part.from_text(text=grounded_q)
        contents = [genai_types.Content(role="user", parts=[img_part, text_part])]

        last_err: Optional[Exception] = None
        for model_name in candidates:
            try:
                t0 = time.time()
                response = self._gemini_client.models.generate_content(
                    model=model_name,
                    contents=contents,
                )
                ans = response.text.strip() if response.text else ""
                if ans:
                    elapsed = time.time() - t0
                    ai_failover.gemini_breaker.record_success(elapsed)
                    logger.info(
                        f"[CAMERA_VISION] Gemini '{model_name}' responded in {elapsed:.2f}s: {ans[:100]}"
                    )
                    return ans
            except Exception as e:
                last_err = e
                logger.warning(f"[CAMERA_VISION] Model '{model_name}' failed: {e}")
                demote_model(model_name)

        if last_err:
            ai_failover.gemini_breaker.record_failure(last_err)
        return f"I captured a live frame from your camera, sir, but Gemini Vision failed: {last_err}"

    @staticmethod
    def _format_speech(answer: str) -> str:
        low = answer.lower()
        if low.startswith("sir") or "sir." in low or "sir," in low:
            return answer
        return f"Sir, {answer}"

    # ── Public API ────────────────────────────────────────────────────────────

    def identify_object(self, question_hint: str = "", frontend_frame_b64: Optional[str] = None) -> Dict[str, Any]:
        frame, meta = self._resolve_live_frame(frontend_frame_b64)
        if frame is None:
            return {
                "success": False,
                "camera_active": False,
                "speech_response": (
                    "I could not capture a live frame from your webcam, sir. "
                    "Please check that another app isn't exclusively blocking the camera."
                )
            }

        hint = question_hint.strip()
        if hint:
            if not any(w in hint.lower() for w in ("brand", "company", "manufacturer", "label")):
                q = (
                    f"{hint} Explicitly identify the object AND carefully read and state any "
                    "visible brand name, company name, or product label."
                )
            else:
                q = hint
        else:
            q = (
                "What object is the person holding or showing to the camera? "
                "If it is a product or food item, identify the brand name and company name if visible. "
                "Be specific and concise."
            )
        answer = self._ask_gemini_vision(frame, q, meta)
        return {
            "success": True,
            "camera_active": True,
            "capture_meta": meta,
            "speech_response": self._format_speech(answer),
            "vision_response": answer,
        }

    def describe_surroundings(self, focus: str = "", frontend_frame_b64: Optional[str] = None) -> Dict[str, Any]:
        frame, meta = self._resolve_live_frame(frontend_frame_b64)
        if frame is None:
            return {
                "success": False,
                "camera_active": False,
                "speech_response": "I could not capture a live frame from your webcam, sir."
            }

        q = focus.strip() if focus.strip() else (
            "Describe what you see in this live webcam image: the person (if visible), lighting, "
            "background, surroundings, room, and any notable objects. Be concise and accurate."
        )
        answer = self._ask_gemini_vision(frame, q, meta)
        return {
            "success": True,
            "camera_active": True,
            "capture_meta": meta,
            "speech_response": self._format_speech(answer),
            "vision_response": answer,
        }

    def answer_visual_question(self, question: str, frontend_frame_b64: Optional[str] = None) -> Dict[str, Any]:
        frame, meta = self._resolve_live_frame(frontend_frame_b64)
        if frame is None:
            return {
                "success": False,
                "camera_active": False,
                "speech_response": (
                    "I could not capture a live frame from your webcam, sir. "
                    "Please check that another app isn't exclusively blocking the camera."
                )
            }
        answer = self._ask_gemini_vision(frame, question, meta)
        return {
            "success": True,
            "camera_active": True,
            "capture_meta": meta,
            "speech_response": self._format_speech(answer),
            "vision_response": answer,
        }


camera_vision = CameraVisionService()
