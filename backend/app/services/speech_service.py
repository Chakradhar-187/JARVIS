import re
import io
import asyncio
import logging
from typing import Dict, Any, Optional
from google import genai
from google.genai import types
from ..config import settings

logger = logging.getLogger("jarvis.speech")

STT_GEMINI_FALLBACKS = [
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
]


class SpeechService:
    def __init__(self):
        self.client: Optional[genai.Client] = None
        if settings.GEMINI_API_KEY:
            try:
                self.client = genai.Client(
                    api_key=settings.GEMINI_API_KEY,
                    http_options=types.HttpOptions(
                        timeout=35000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
                logger.info("Speech recognition initialized with Gemini SDK.")
            except Exception as e:
                logger.error(f"Failed to initialize Gemini speech client: {e}")

    @property
    def is_available(self) -> bool:
        if (self.client is not None and bool(settings.GEMINI_API_KEY)) or bool(settings.GROQ_API_KEY):
            return True
        try:
            from ..phase10.offline import offline_intelligence

            return bool(offline_intelligence.get_status().get("hardware", {}).get("cached_whisper_models"))
        except Exception:
            return False

    @staticmethod
    def detect_language(text: str) -> str:
        telugu_pattern = re.compile(r'[\u0C00-\u0C7F]')
        if telugu_pattern.search(text):
            return "te"
        return "en"

    async def _transcribe_offline(self, audio_bytes: bytes, mime_type: str) -> Dict[str, Any]:
        from ..phase10.offline import offline_intelligence

        off_res = await asyncio.to_thread(offline_intelligence.transcribe_offline_sync, audio_bytes, mime_type)
        raw_text = str(off_res.get("text") or "").strip()
        logger.info(f"STT via Offline {off_res.get('provider')}: {raw_text[:80]}")
        return {
            "text": raw_text,
            "language": off_res.get("language", "en"),
            "provider": off_res.get("provider", "faster_whisper_offline"),
            "offline": True,
            "success": True,
        }

    async def transcribe_audio(
        self, audio_bytes: bytes, mime_type: str = "audio/webm"
    ) -> Dict[str, Any]:
        if not audio_bytes or len(audio_bytes) < 100:
            return {"text": "", "language": "en", "success": False, "error": "Audio stream too short or empty."}

        # Zero-cloud offline boundary: when offline, skip Gemini & Groq completely
        try:
            from ..phase11.local_llm import local_llm_engine

            if local_llm_engine.is_effectively_offline():
                return await self._transcribe_offline(audio_bytes, mime_type)
        except Exception:
            pass

        if not self.is_available:
            raise RuntimeError("Neither Gemini nor Groq Whisper is configured for speech transcription.")

        if "webm" in mime_type.lower():
            clean_mime = "audio/webm"
            ext = "webm"
        elif "wav" in mime_type.lower():
            clean_mime = "audio/wav"
            ext = "wav"
        elif "mp3" in mime_type.lower() or "mpeg" in mime_type.lower():
            clean_mime = "audio/mp3"
            ext = "mp3"
        elif "ogg" in mime_type.lower():
            clean_mime = "audio/ogg"
            ext = "ogg"
        elif "mp4" in mime_type.lower():
            clean_mime = "audio/mp4"
            ext = "mp4"
        else:
            clean_mime = "audio/webm"
            ext = "webm"

        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime)
        prompt = (
            "Transcribe the spoken audio verbatim in English. "
            "Do not translate. Do not add commentary, notes, quotation marks, or explanatory text. "
            "Output ONLY the accurate English transcription."
        )

        # 1. Try Gemini candidate models in order (handles 503/404 spikes cleanly)
        from .gemini_service import get_ordered_models, demote_model
        candidates = get_ordered_models(settings.GEMINI_MODEL)

        last_err: Optional[Exception] = None
        if self.client and settings.GEMINI_API_KEY:
            for model_name in candidates:
                try:
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model=model_name,
                        contents=[audio_part, prompt],
                    )
                    raw_text = response.text.strip() if response.text else ""
                    logger.info(f"STT via '{model_name}': {raw_text[:80]}")
                    return {
                        "text": raw_text,
                        "language": "en",
                        "success": True,
                    }
                except Exception as e:
                    last_err = e
                    logger.warning(f"Gemini STT '{model_name}' failed: {e}")
                    demote_model(model_name)

        # 2. Fallback to Groq Whisper-Large-v3-Turbo (non-blocking worker thread)
        if settings.GROQ_API_KEY:
            try:
                from groq import Groq
                g_client = Groq(api_key=settings.GROQ_API_KEY)
                bio = io.BytesIO(audio_bytes)
                bio.name = f"audio.{ext}"
                tr = await asyncio.to_thread(
                    g_client.audio.transcriptions.create,
                    file=bio,
                    model="whisper-large-v3-turbo",
                    language="en",
                    response_format="text",
                )
                raw_text = str(tr).strip()
                logger.info(f"STT via Groq whisper-large-v3-turbo: {raw_text[:80]}")
                return {
                    "text": raw_text,
                    "language": "en",
                    "success": True,
                }
            except Exception as ge:
                logger.error(f"Groq Whisper STT fallback failed: {ge}")
                last_err = ge

        # 3. Phase 10 Offline Fallback: Pre-cached local Faster-Whisper (tiny.en / small, CPU int8)
        try:
            return await self._transcribe_offline(audio_bytes, mime_type)
        except Exception as oe:
            logger.error(f"Offline Faster-Whisper STT fallback failed: {oe}")
            last_err = oe

        if last_err:
            raise last_err
        raise RuntimeError("Speech transcription failed across all providers.")


speech_service = SpeechService()
