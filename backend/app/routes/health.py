from fastapi import APIRouter
from ..config import settings
from ..services.gemini_service import gemini_service
from ..services.groq_service import groq_service
from ..services.fish_audio_service import fish_audio_service
from ..services.ai_failover import ai_failover
from ..phase11.local_llm import local_llm_engine

router = APIRouter(tags=["Health"])

@router.get("/health")
async def health_check():
    gemini_stat = gemini_service.get_status()
    groq_stat = groq_service.get_status()
    llm_stat = local_llm_engine.get_status()
    return {
        "status": "offline" if llm_stat.get("effectively_offline") else "online",
        "system": "JARVIS Desktop AI Brain",
        "version": "4.0.0",
        "services": {
            "gemini": gemini_service.is_available,
            "groq": groq_service.is_available,
            "fish_audio": fish_audio_service.is_available,
            "local_llm": bool(llm_stat.get("model_ready")),
            "offline_mode": bool(llm_stat.get("effectively_offline")),
            "automation": True,
            "parallel_ai": True,
            "phase4_memory": True,
            "phase4_files": True,
            "phase4_assistant": True,
            "phase4_screen": True,
        },
        "providers": {
            "gemini": gemini_stat,
            "groq": groq_stat,
            "local_llm": llm_stat,
            "circuit_breakers": ai_failover.get_status(),
        },
        "models": {
            "primary": settings.GEMINI_MODEL,
            "secondary": settings.GROQ_MODEL,
            "voice_id": settings.FISH_VOICE_ID,
        },
        "languages": ["en"],
    }
