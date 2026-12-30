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
        """Phase 22: English-only assistant mode (always returns 'en')."""
        return "en"

    async def _transcribe_offline(self, audio_bytes: bytes, mime_type: str, language: str = "en") -> Dict[str, Any]:
        from ..phase10.offline import offline_intelligence

        off_res = await asyncio.to_thread(offline_intelligence.transcribe_offline_sync, audio_bytes, mime_type, "en")
        raw_text = str(off_res.get("text") or "").strip()
        logger.info(f"STT via Offline {off_res.get('provider')} [en]: {raw_text[:80]}")
        return {
            "text": raw_text,
            "language": "en",
            "provider": off_res.get("provider", "faster_whisper_offline"),
            "offline": True,
            "success": True,
        }

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        mime_type: str = "audio/webm",
        language: str = "en",
        prefer_fast_stt: bool = True,
    ) -> Dict[str, Any]:
        if not audio_bytes or len(audio_bytes) < 100:
            return {"text": "", "language": "en", "success": False, "error": "Audio stream too short or empty."}

        # Phase 22: English-only optimization — always force 'en' & Groq whisper-large-v3-turbo first!
        lang_pref = "en"

        # Zero-cloud offline boundary: when offline, skip Gemini & Groq completely
        try:
            from ..phase11.local_llm import local_llm_engine

            if local_llm_engine.is_effectively_offline():
                return await self._transcribe_offline(audio_bytes, mime_type, lang_pref)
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

        async def _try_groq_whisper() -> Optional[Dict[str, Any]]:
            nonlocal last_err
            if not settings.GROQ_API_KEY:
                return None
            groq_stt_model = (
                "whisper-large-v3-turbo"
                if lang_pref == "en"
                else "whisper-large-v3"
            )
            try:
                from groq import Groq

                g_client = Groq(api_key=settings.GROQ_API_KEY)
                bio = io.BytesIO(audio_bytes)
                bio.name = f"audio.{ext}"
                tr_kwargs: Dict[str, Any] = {
                    "file": bio,
                    "model": groq_stt_model,
                    "response_format": "text",
                }
                if lang_pref == "en":
                    tr_kwargs["language"] = "en"
                elif lang_pref == "te":
                    tr_kwargs["language"] = "te"
                else:
                    tr_kwargs["prompt"] = (
                        "Natural commands in English, Telugu, and mixed Telugu-English (e.g. Chrome open cheyi, "
                        "WhatsApp lo message pettu, Hyderabad lo weather cheppu)."
                    )
                tr = await asyncio.to_thread(
                    g_client.audio.transcriptions.create,
                    **tr_kwargs,
                )
                raw_text = str(tr).strip()
                detected = self.detect_language(raw_text)
                logger.info(f"STT via Groq {groq_stt_model} [{detected}]: {raw_text[:80]}")
                return {
                    "text": raw_text,
                    "language": detected,
                    "provider": f"groq:{groq_stt_model}",
                    "success": True,
                }
            except Exception as ge:
                logger.warning(f"Groq Whisper STT failed ({groq_stt_model}): {ge}")
                last_err = ge
                return None

        last_err: Optional[Exception] = None

        # Fast streaming path (Phase 13 EarlyTranscriber / real-time WS): Groq LPU Whisper first (~300-650ms)
        if prefer_fast_stt:
            fast_res = await _try_groq_whisper()
            if fast_res and fast_res.get("text"):
                return fast_res

        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime)
        if lang_pref == "en":
            prompt = (
                "Transcribe the spoken audio verbatim in English (preserving Indian names, cities, or terms naturally if spoken). "
                "Do not add commentary, notes, or quotation marks. Output ONLY the accurate transcription."
            )
        elif lang_pref == "te":
            prompt = (
                "Transcribe the spoken Telugu (or mixed Telugu-English) audio verbatim in its original words. "
                "Preserve English app/brand words (e.g. Chrome, WhatsApp, Notepad, YouTube, Hyderabad). "
                "Do not translate or add commentary. Output ONLY the exact transcription."
            )
        else:
            prompt = (
                "Transcribe the spoken audio verbatim in its natural language(s): English, Telugu, or mixed Telugu-English (Tenglish). "
                "Do NOT translate between Telugu and English. Keep English app, website, city, and technical names in clear spelling. "
                "Do not add commentary, notes, or quotation marks. Output ONLY the accurate transcription."
            )

        # Gemini candidate models in order (handles 503/404 spikes cleanly)
        from .gemini_service import get_ordered_models, demote_model
        candidates = get_ordered_models(settings.GEMINI_MODEL)

        if self.client and settings.GEMINI_API_KEY:
            for model_name in candidates:
                try:
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model=model_name,
                        contents=[audio_part, prompt],
                    )
                    raw_text = response.text.strip() if response.text else ""
                    detected = self.detect_language(raw_text)
                    logger.info(f"STT via '{model_name}' [{detected}]: {raw_text[:80]}")
                    return {
                        "text": raw_text,
                        "language": detected,
                        "provider": f"gemini:{model_name}",
                        "success": True,
                    }
                except Exception as e:
                    last_err = e
                    logger.warning(f"Gemini STT '{model_name}' failed: {e}")
                    demote_model(model_name)

        # Fallback to Groq multilingual Whisper if not already tried first
        if not prefer_fast_stt:
            groq_res = await _try_groq_whisper()
            if groq_res is not None:
                return groq_res

        # Phase 10 Offline Fallback: Pre-cached local Faster-Whisper (multilingual small / tiny, CPU int8)
        try:
            return await self._transcribe_offline(audio_bytes, mime_type, lang_pref)
        except Exception as oe:
            logger.error(f"Offline Faster-Whisper STT fallback failed: {oe}")
            last_err = oe

        if last_err:
            raise last_err
        raise RuntimeError("Speech transcription failed across all providers.")


speech_service = SpeechService()
