from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, Query, Response
from pydantic import BaseModel, Field
from typing import Optional
from ..services.speech_service import speech_service
from ..services.fish_audio_service import fish_audio_service, TEST_PROMPTS
from ..security.http_auth import require_control_token
from ..config import settings

router = APIRouter(
    prefix="/api/audio",
    tags=["Audio"],
    dependencies=[Depends(require_control_token)],
)


class TtsRequest(BaseModel):
    text: str = Field(..., min_length=1)
    format: Optional[str] = "mp3"


@router.post("/transcribe")
async def transcribe(
    file: UploadFile = File(...),
):
    try:
        audio_bytes = await file.read()
        mime_type = file.content_type or "audio/webm"
        result = await speech_service.transcribe_audio(audio_bytes, mime_type)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {e}")


@router.post("/tts")
async def text_to_speech(request: TtsRequest):
    from ..phase11.local_llm import local_llm_engine

    # Offline boundary: skip Fish Audio when offline and use local SAPI5 WAV directly
    if fish_audio_service.is_available and not local_llm_engine.is_effectively_offline():
        try:
            # Clean unmodified MP3 bytes from Fish Audio; frontend audioService prepends
            # a mathematically exact PCM silence buffer after decoding for Bluetooth A2DP warmup.
            audio_bytes = await fish_audio_service.generate_speech(request.text, request.format)
            return Response(
                content=audio_bytes,
                media_type="audio/mpeg",
                headers={"X-Jarvis-TTS-Provider": "fish_audio"},
            )
        except Exception as e:
            # Fall back smoothly to Windows SAPI5 offline TTS only if Fish Audio is unreachable
            import asyncio
            try:
                from ..phase10.offline import offline_intelligence

                wav_bytes = await asyncio.to_thread(offline_intelligence.synthesize_offline_tts_wav, request.text)
                if wav_bytes:
                    return Response(
                        content=wav_bytes,
                        media_type="audio/wav",
                        headers={"X-Jarvis-TTS-Provider": "sapi5_offline"},
                    )
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"TTS generation error: {e}")

    # Offline fallback if Fish Audio key is absent
    import asyncio
    try:
        from ..phase10.offline import offline_intelligence

        wav_bytes = await asyncio.to_thread(offline_intelligence.synthesize_offline_tts_wav, request.text)
        if wav_bytes:
            return Response(
                content=wav_bytes,
                media_type="audio/wav",
                headers={"X-Jarvis-TTS-Provider": "sapi5_offline"},
            )
    except Exception:
        pass
    raise HTTPException(status_code=503, detail="Fish Audio is not configured and offline SAPI5 fallback failed.")


@router.get("/test-voice")
async def test_voice(lang: str = Query("en", pattern="^(en)$")):
    """
    Test personal voice on the required sample English sentence:
    - English: 'Hello! I am JARVIS, your personal AI assistant. How may I help you today?'
    """
    if not fish_audio_service.is_available:
        raise HTTPException(status_code=503, detail="Fish Audio is not configured.")
    try:
        audio_bytes = await fish_audio_service.test_voice(lang)
        prompt_used = TEST_PROMPTS.get(lang, "")
        headers = {
            "Content-Disposition": f'inline; filename="jarvis_test_{lang}.mp3"',
            "X-Jarvis-Voice-Id": settings.FISH_VOICE_ID,
            "X-Jarvis-Prompt": prompt_used,
        }
        return Response(content=audio_bytes, media_type="audio/mpeg", headers=headers)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Voice test error: {e}")
