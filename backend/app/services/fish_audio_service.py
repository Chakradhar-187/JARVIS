import logging
import httpx
from typing import AsyncGenerator, Optional
from ..config import settings

logger = logging.getLogger("jarvis.fish_audio")

TEST_PROMPTS = {
    "auto": "Hello! I am JARVIS, your personal AI assistant. How may I help you today?",
    "en": "Hello! I am JARVIS, your personal AI assistant. How may I help you today?",
    "te": "Hello sir! Nenu mee JARVIS assistant ni. Ee roju meeku ela sahayam cheyali?",
    "en-te": "Hello sir! JARVIS ready ga undi. Cheppandi, ee task start cheddam?",
}

class FishAudioService:
    def __init__(self):
        self.api_key = settings.FISH_API_KEY
        self.voice_id = settings.FISH_VOICE_ID
        self.api_url = settings.FISH_API_URL
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=4.0),
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=8, keepalive_expiry=45.0),
            )
        return self._client

    @property
    def is_available(self) -> bool:
        return bool(self.api_key) and bool(self.voice_id)

    async def generate_speech(self, text: str, format: str = "mp3") -> bytes:
        if not self.is_available:
            raise RuntimeError("Fish Audio API key or Voice ID is not configured in .env.")
        
        clean_text = text.strip()
        if not clean_text:
            return b""

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "text": clean_text,
            "reference_id": self.voice_id,
            "format": format,
        }

        client = self._get_client()
        try:
            response = await client.post(self.api_url, headers=headers, json=payload)
            if response.status_code != 200:
                logger.error(f"Fish Audio error [{response.status_code}]: {response.text[:200]}")
                raise RuntimeError(f"Fish Audio TTS failed with status {response.status_code}")
            return response.content
        except RuntimeError:
            raise
        except Exception as e:
            # Reset pooled client on stale connection errors so next call reconnects cleanly
            try:
                await client.aclose()
            except Exception:
                pass
            self._client = None
            logger.error(f"Fish Audio request failed: {e}")
            raise

    async def stream_speech(self, text: str, format: str = "mp3") -> AsyncGenerator[bytes, None]:
        if not self.is_available:
            raise RuntimeError("Fish Audio API key or Voice ID is not configured in .env.")

        clean_text = text.strip()
        if not clean_text:
            return

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "text": clean_text,
            "reference_id": self.voice_id,
            "format": format,
        }

        client = self._get_client()
        async with client.stream("POST", self.api_url, headers=headers, json=payload) as response:
            if response.status_code != 200:
                err_msg = await response.aread()
                logger.error(f"Fish Audio streaming error [{response.status_code}]: {err_msg.decode('utf-8', errors='ignore')[:200]}")
                raise RuntimeError(f"Fish Audio TTS failed: status {response.status_code}")
            async for chunk in response.aiter_bytes(chunk_size=4096):
                if chunk:
                    yield chunk

    async def test_voice(self, language: str = "en") -> bytes:
        target_text = TEST_PROMPTS.get(language, TEST_PROMPTS["en"])
        logger.info(f"Generating test voice sample for [{language}] with voice ID [{self.voice_id}]")
        return await self.generate_speech(target_text)

fish_audio_service = FishAudioService()
