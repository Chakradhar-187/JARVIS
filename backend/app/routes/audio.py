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
    purpose: Optional[str] = "response"
    identity: Optional[str] = None
    online: Optional[bool] = None
    force_fresh: bool = False


@router.post("/transcribe")
async def transcribe(
    file: UploadFile = File(...),
    language: str = Form("en"),
):
    try:
        audio_bytes = await file.read()
        mime_type = file.content_type or "audio/webm"
        result = await speech_service.transcribe_audio(audio_bytes, mime_type, language="en", prefer_fast_stt=True)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {e}")


@router.post("/tts")
async def text_to_speech(request: TtsRequest):
    from ..phase16.voice_engine import dual_voice_engine

    try:
        res = await dual_voice_engine.synthesize(
            request.text,
            identity=request.identity,
            purpose=request.purpose or "response",
            online=request.online,
            fmt=request.format or "mp3",
            force_fresh=request.force_fresh,
        )
        return Response(
            content=res.audio_bytes,
            media_type=res.media_type,
            headers=res.headers(),
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"TTS generation error: {e}")


@router.get("/test-voice")
async def test_voice(lang: str = Query("en", pattern="^en$")):
    """
    Test personal voice (English-only).
    """
    if not fish_audio_service.is_available:
        raise HTTPException(status_code=503, detail="Fish Audio is not configured.")
    try:
        audio_bytes = await fish_audio_service.test_voice(lang)
        prompt_used = TEST_PROMPTS.get(lang, TEST_PROMPTS["en"])
        headers = {
            "Content-Disposition": f'inline; filename="jarvis_test_{lang}.mp3"',
            "X-Jarvis-Voice-Id": settings.FISH_VOICE_ID,
            "X-Jarvis-Prompt": prompt_used,
        }
        return Response(content=audio_bytes, media_type="audio/mpeg", headers=headers)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Voice test error: {e}")
