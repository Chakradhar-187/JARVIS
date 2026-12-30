import logging
import time
import re
import asyncio
from datetime import datetime
from typing import AsyncGenerator, List, Dict, Any, Optional
from google import genai
from google.genai import types
from ..config import settings

logger = logging.getLogger("jarvis.gemini")

# Ordered model fallback cascade verified live against Google API
GEMINI_FALLBACK_MODELS = [
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

# Shared transient backoff registry:
# - _DEGRADED_MODELS: demoted to tail (short burst 429/503)
# - _HARD_SKIP_MODELS: omitted from candidate lists until expiry (daily quota 429, 404, or 504 DEADLINE_EXCEEDED)
_DEGRADED_MODELS: Dict[str, float] = {}
_HARD_SKIP_MODELS: Dict[str, float] = {}


def demote_model(model_name: str, ttl_sec: float = 300.0, *, hard_skip: bool = False) -> None:
    until = time.time() + max(5.0, float(ttl_sec))
    _DEGRADED_MODELS[model_name] = max(_DEGRADED_MODELS.get(model_name, 0.0), until)
    if hard_skip:
        _HARD_SKIP_MODELS[model_name] = max(_HARD_SKIP_MODELS.get(model_name, 0.0), until)


def is_model_hard_skipped(model_name: str) -> bool:
    return _HARD_SKIP_MODELS.get(model_name, 0.0) > time.time()


def record_model_error(model_name: str, error: Exception) -> float:
    """Classify Gemini error, update shared cooldowns/hard-skips, and return suggested retry wait (sec)."""
    err_s = str(error)
    low = err_s.lower()
    is_daily_429 = (
        "perday" in low
        or "per day" in low
        or "free_tier_requests" in low
        or ("requests per day" in low)
    )
    if "404" in err_s or "NOT_FOUND" in err_s or is_daily_429:
        demote_model(model_name, ttl_sec=3600.0, hard_skip=True)
        return 3600.0
    if "504" in err_s or "DEADLINE_EXCEEDED" in err_s or "timed out" in low:
        demote_model(model_name, ttl_sec=600.0, hard_skip=True)
        return 600.0
    m = re.search(r"retry in (\d+(?:\.\d+)?)s", err_s, re.IGNORECASE)
    if not m:
        m = re.search(r"retryDelay['\":\s]+(\d+)s", err_s, re.IGNORECASE)
    retry_sec = 45.0
    if m:
        try:
            retry_sec = max(5.0, min(float(m.group(1)) + 1.0, 120.0))
        except ValueError:
            pass
    if "429" in err_s or "RESOURCE_EXHAUSTED" in err_s or "503" in err_s or "UNAVAILABLE" in err_s:
        demote_model(model_name, ttl_sec=max(retry_sec, 90.0), hard_skip=False)
        return retry_sec
    demote_model(model_name, ttl_sec=30.0, hard_skip=False)
    return 15.0


def get_ordered_models(primary_model: Optional[str], *, include_hard_skipped: bool = False) -> List[str]:
    now = time.time()
    raw = []
    for m in [primary_model, *GEMINI_FALLBACK_MODELS]:
        if m and m not in raw:
            raw.append(m)
    healthy = [m for m in raw if _DEGRADED_MODELS.get(m, 0) <= now and _HARD_SKIP_MODELS.get(m, 0) <= now]
    degraded = [m for m in raw if _DEGRADED_MODELS.get(m, 0) > now and _HARD_SKIP_MODELS.get(m, 0) <= now]
    if include_hard_skipped:
        skipped = [m for m in raw if _HARD_SKIP_MODELS.get(m, 0) > now]
        return healthy + degraded + skipped
    return healthy + degraded


class GeminiService:
    def __init__(self):
        self.api_key = settings.GEMINI_API_KEY
        self.model = settings.GEMINI_MODEL
        self.client: Optional[genai.Client] = None
        self._cooldown_until: float = 0.0
        self._cooldown_reason: str = ""
        self._last_error: Optional[str] = None
        self.last_usage: Dict[str, Any] = {"model": self.model, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        if self.api_key:
            try:
                self.client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(
                        timeout=22000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
                logger.info(f"Gemini client initialized with model: {self.model}")
            except Exception as e:
                logger.error(f"Failed to initialize Gemini client: {e}")

    def _candidate_models(self) -> List[str]:
        return get_ordered_models(self.model)

    @staticmethod
    def _is_retryable_model_error(error: Exception) -> bool:
        s = str(error)
        return any(
            tok in s
            for tok in (
                "503",
                "504",
                "DEADLINE_EXCEEDED",
                "UNAVAILABLE",
                "404",
                "NOT_FOUND",
                "429",
                "RESOURCE_EXHAUSTED",
                "timed out",
            )
        )

    @property
    def is_available(self) -> bool:
        if not self.client or not bool(self.api_key):
            return False
        if time.time() < self._cooldown_until:
            return False
        return True

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        in_cooldown = now < self._cooldown_until
        remaining = max(0, int(self._cooldown_until - now)) if in_cooldown else 0
        return {
            "configured": bool(self.api_key),
            "available": self.is_available,
            "in_cooldown": in_cooldown,
            "cooldown_remaining_sec": remaining,
            "cooldown_reason": self._cooldown_reason if in_cooldown else None,
            "model": self.model,
            "last_error": self._last_error,
        }

    def simulate_quota_exhausted(self, duration_sec: float = 60.0):
        """Used for testing quota exhaustion behavior safely."""
        self._cooldown_until = time.time() + duration_sec
        self._cooldown_reason = "Simulated 429 RESOURCE_EXHAUSTED daily limit exceeded."
        self._last_error = "HTTP 429: Simulated quota limit exceeded."
        logger.warning(f"Gemini simulated quota exhaustion engaged for {duration_sec}s.")

    def reset_cooldown(self):
        self._cooldown_until = 0.0
        self._cooldown_reason = ""
        self._last_error = None
        logger.info("Gemini quota cooldown manually reset.")

    def _handle_error(self, error: Exception):
        err_str = str(error)
        self._last_error = err_str

        if "429" in err_str or "503" in err_str or "RESOURCE_EXHAUSTED" in err_str or "UNAVAILABLE" in err_str or "quota" in err_str.lower():
            retry_match = re.search(r"retryDelay['\":\s]+(\d+)s", err_str)
            if not retry_match:
                retry_match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str)

            if retry_match:
                retry_sec = float(retry_match.group(1))
            elif "503" in err_str or "UNAVAILABLE" in err_str:
                retry_sec = 30.0
            else:
                retry_sec = 120.0

            self._cooldown_until = time.time() + retry_sec
            if "503" in err_str or "UNAVAILABLE" in err_str:
                self._cooldown_reason = f"Gemini temporary demand spike (HTTP 503). Cooldown active for {int(retry_sec)}s."
            else:
                self._cooldown_reason = f"Quota limit exceeded (HTTP 429). Cooldown active for {int(retry_sec)}s."

            logger.warning(
                f"Gemini entered cooldown for {int(retry_sec)}s until {time.ctime(self._cooldown_until)}. "
                f"Reason: {self._cooldown_reason}"
            )
        else:
            logger.error(f"Gemini error: {err_str}")

    def _build_contents(self, prompt: str, history: Optional[List[Dict[str, str]]] = None) -> List[types.Content]:
        from ..security.redaction import redact_for_cloud

        contents: List[types.Content] = []
        if history:
            for msg in history:
                role = "user" if msg.get("role") == "user" else "model"
                raw_text = msg.get("content", "").strip()
                if raw_text:
                    clean_hist, _ = redact_for_cloud(raw_text, mode="cloud_history")
                    contents.append(types.Content(role=role, parts=[types.Part.from_text(text=clean_hist)]))
        clean_prompt, _ = redact_for_cloud(prompt, mode="cloud_prompt")
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=clean_prompt)]))
        return contents

    async def generate_response(
        self, prompt: str, history: Optional[List[Dict[str, str]]] = None
    ) -> str:
        if not self.is_available:
            now = time.time()
            if now < self._cooldown_until:
                rem = int(self._cooldown_until - now)
                raise RuntimeError(f"Gemini is in cooldown ({rem}s remaining): {self._cooldown_reason}")
            raise RuntimeError("Gemini API key is not configured or client failed to initialize.")

        from ..phase16.identity import identity_manager

        contents = self._build_contents(prompt, history)
        config = types.GenerateContentConfig(
            system_instruction=identity_manager.get_system_prompt(offline=False),
            temperature=0.7,
            max_output_tokens=600,
        )

        last_err: Optional[Exception] = None
        for model_name in self._candidate_models():
            try:
                response = await asyncio.to_thread(
                    self.client.models.generate_content,
                    model=model_name,
                    contents=contents,
                    config=config,
                )
                um = getattr(response, "usage_metadata", None)
                self.last_usage = {
                    "model": model_name,
                    "prompt_tokens": int(getattr(um, "prompt_token_count", 0) or 0),
                    "completion_tokens": int(getattr(um, "candidates_token_count", 0) or 0),
                    "total_tokens": int(getattr(um, "total_token_count", 0) or 0),
                }
                return response.text.strip() if response.text else "At your service, sir."
            except Exception as e:
                last_err = e
                logger.warning(f"Gemini model '{model_name}' failed: {e}")
                if self._is_retryable_model_error(e):
                    record_model_error(model_name, e)
                else:
                    break

        if last_err is not None:
            self._handle_error(last_err)
            raise last_err
        raise RuntimeError("Gemini generation failed.")

    async def generate_response_stream(
        self, prompt: str, history: Optional[List[Dict[str, str]]] = None
    ) -> AsyncGenerator[str, None]:
        if not self.is_available:
            now = time.time()
            if now < self._cooldown_until:
                rem = int(self._cooldown_until - now)
                raise RuntimeError(f"Gemini is in cooldown ({rem}s remaining): {self._cooldown_reason}")
            raise RuntimeError("Gemini API key is not configured or client failed to initialize.")

        from ..phase16.identity import identity_manager

        contents = self._build_contents(prompt, history)
        config = types.GenerateContentConfig(
            system_instruction=identity_manager.get_system_prompt(offline=False),
            temperature=0.7,
            max_output_tokens=600,
        )

        last_err: Optional[Exception] = None
        for model_name in self._candidate_models():
            try:
                queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
                loop = asyncio.get_running_loop()

                def _pump_stream(m_name: str = model_name) -> Optional[Exception]:
                    try:
                        stream = self.client.models.generate_content_stream(
                            model=m_name,
                            contents=contents,
                            config=config,
                        )
                        last_um = None
                        for chunk in stream:
                            if getattr(chunk, "usage_metadata", None):
                                last_um = chunk.usage_metadata
                            if chunk.text:
                                loop.call_soon_threadsafe(queue.put_nowait, chunk.text)
                        self.last_usage = {
                            "model": m_name,
                            "prompt_tokens": int(getattr(last_um, "prompt_token_count", 0) or 0),
                            "completion_tokens": int(getattr(last_um, "candidates_token_count", 0) or 0),
                            "total_tokens": int(getattr(last_um, "total_token_count", 0) or 0),
                        }
                        return None
                    except Exception as exc:
                        return exc
                    finally:
                        loop.call_soon_threadsafe(queue.put_nowait, None)

                worker = asyncio.create_task(asyncio.to_thread(_pump_stream))
                emitted_any = False
                while True:
                    piece = await queue.get()
                    if piece is None:
                        break
                    emitted_any = True
                    yield piece

                err_res = await worker
                if err_res is not None:
                    raise err_res
                if emitted_any:
                    return
                raise RuntimeError(f"Gemini stream '{model_name}' yielded 0 tokens.")
            except Exception as e:
                last_err = e
                logger.warning(f"Gemini stream model '{model_name}' failed: {e}")
                if self._is_retryable_model_error(e):
                    record_model_error(model_name, e)
                else:
                    break

        if last_err is not None:
            self._handle_error(last_err)
            raise last_err

    async def generate_vision_response(
        self,
        prompt: str,
        image_b64: str,
        mime_type: str = "image/png",
        active_window_title: Optional[str] = None,
    ) -> str:
        """
        Analyzes a freshly captured live screenshot or camera frame via Gemini Vision.
        Uses a stateless request (no stale chat history) and automatic model fallback.
        """
        if not self.client or not self.api_key:
            return "Vision analysis unavailable: Gemini API client is not configured."

        try:
            import io
            import base64
            import numpy as np
            from PIL import Image
            img_bytes = base64.b64decode(image_b64)
            if len(img_bytes) < 512:
                logger.error(f"[VISION] Refusing empty/corrupt image payload ({len(img_bytes)} bytes).")
                return "I could not capture a valid image frame, sir."
            with Image.open(io.BytesIO(img_bytes)) as im:
                im_rgb = im.convert("RGB")
                iw, ih = im_rgb.size
                if iw < 100 or ih < 100:
                    logger.error(f"[VISION] Refusing invalid image dimensions ({iw}x{ih}).")
                    return "I could not capture a valid image frame, sir."
                arr = np.asarray(im_rgb, dtype=np.float32)
                if float(arr.max()) < 4.0 and float(arr.std()) < 0.5:
                    logger.error("[VISION] Refusing completely blank/black image payload.")
                    return "The captured frame appears completely blank or dark, sir."

            from ..security.redaction import redact_for_cloud, sanitize_window_title

            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            safe_title = sanitize_window_title(active_window_title or "")
            clean_prompt, _ = redact_for_cloud(prompt, mode="vision_prompt")
            win_ctx = f" Active OS foreground window: '{safe_title}'." if safe_title else ""
            grounded_prompt = (
                f"[FRESH LIVE DESKTOP SCREENSHOT CAPTURED AT {ts}]{win_ctx}\n"
                "CRITICAL ANTI-HALLUCINATION RULES:\n"
                "1. Describe ONLY what is visibly rendered in THIS attached screenshot right now. NEVER guess from prior conversation.\n"
                "2. If Google Chrome or YouTube is visible: explicitly state the website, the YouTube video / song / lecture / class title visible on screen, and the visible channel or creator name.\n"
                "3. If Notepad is visible: read and describe the actual code or text written inside Notepad.\n"
                "4. If Terminal / PowerShell / Command Prompt is visible: describe the command or output running in the Terminal.\n"
                "5. If the JARVIS glowing arc-reactor HUD interface itself is the main thing on screen: recognize it and say 'Sir, you are looking at my interface, I am running right here.' alongside any other brief status.\n\n"
                f"User question: {clean_prompt}"
            )
            # Compress to JPEG (max 1280px wide, quality=75) to avoid 504 on large PNG frames
            try:
                buf = io.BytesIO()
                # Downscale if wider than 1280
                if iw > 1280:
                    ratio = 1280 / iw
                    new_size = (1280, int(ih * ratio))
                    im_rgb = im_rgb.resize(new_size, Image.LANCZOS)
                    iw, ih = im_rgb.size
                im_rgb.save(buf, format="JPEG", quality=75, optimize=True)
                img_bytes = buf.getvalue()
                mime_type = "image/jpeg"
            except Exception as _jpeg_err:
                logger.warning(f"[VISION] JPEG compression failed ({_jpeg_err}), sending original.")

            logger.info(
                f"[VISION] Sending live image ({len(img_bytes)} bytes, mime={mime_type}, ts={ts}, win={active_window_title!r})"
            )

            from ..phase16.identity import identity_manager

            img_part = types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
            text_part = types.Part.from_text(text=grounded_prompt)
            contents = [types.Content(role="user", parts=[img_part, text_part])]
            config = types.GenerateContentConfig(
                system_instruction=identity_manager.get_system_prompt(offline=False),
                temperature=0.2,
                max_output_tokens=600,
            )

            last_err: Optional[Exception] = None
            for model_name in self._candidate_models():
                try:
                    t0 = time.time()
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model=model_name,
                        contents=contents,
                        config=config,
                    )
                    ans = response.text.strip() if response.text else ""
                    if ans:
                        dt_ms = (time.time() - t0) * 1000.0
                        um = getattr(response, "usage_metadata", None)
                        pt = int(getattr(um, "prompt_token_count", 0) or 0)
                        ct = int(getattr(um, "candidates_token_count", 0) or 0)
                        tt = int(getattr(um, "total_token_count", 0) or (pt + ct))
                        self.last_usage = {"model": model_name, "prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt}
                        try:
                            from ..phase8.trace_store import trace_store
                            trace_store.record_quick_trace(
                                source="vision",
                                query=prompt,
                                response_preview=ans,
                                model=model_name,
                                provider="gemini_vision",
                                latency_ms=dt_ms,
                                prompt_tokens=pt,
                                completion_tokens=ct,
                                total_tokens=tt,
                            )
                        except Exception:
                            pass
                        logger.info(f"[VISION] Success via '{model_name}' in {dt_ms/1000.0:.2f}s: {ans[:100]}")
                        return ans
                except Exception as e:
                    last_err = e
                    logger.warning(f"[VISION] Model '{model_name}' failed: {e}")
                    if self._is_retryable_model_error(e):
                        record_model_error(model_name, e)
                    else:
                        break

            return f"I captured the live image, sir, but vision analysis encountered an error: {last_err}"
        except Exception as e:
            logger.error(f"Gemini vision error: {e}")
            return f"I captured the live image, sir, but vision analysis encountered an error: {e}"


gemini_service = GeminiService()

