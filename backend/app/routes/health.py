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
    from ..phase16.connectivity import connectivity_monitor
    from ..phase16.identity import identity_manager
    from ..phase18.free_providers import nvidia_provider, openrouter_provider

    gemini_stat = gemini_service.get_status()
    groq_stat = groq_service.get_status()
    llm_stat = local_llm_engine.get_status()
    conn_stat = connectivity_monitor.get_status()
    ident_stat = identity_manager.get_status(internet_online=conn_stat["internet_online"])
    return {
        "status": "online" if conn_stat["internet_online"] else "offline",
        "internet_online": bool(conn_stat["internet_online"]),
        "ai_providers_degraded": bool(conn_stat.get("ai_providers_degraded")),
        "identity": ident_stat,
        "system": "JARVIS Desktop AI Brain",
        "version": "4.0.0",
        "services": {
            "gemini": gemini_service.is_available,
            "groq": groq_service.is_available,
            "fish_audio": fish_audio_service.is_available,
            "local_llm": bool(llm_stat.get("model_ready")),
            "offline_mode": bool(not conn_stat["internet_online"]),
            "automation": True,
            "parallel_ai": True,
            "phase4_memory": True,
            "phase4_files": True,
            "phase4_assistant": True,
            "phase4_screen": True,
            "phase16_dual_identity": True,
            "nvidia_free": nvidia_provider.is_available,
            "openrouter_free": openrouter_provider.is_available,
            "free_only_policy": True,
        },
        "providers": {
            "gemini": gemini_stat,
            "groq": groq_stat,
            "nvidia": nvidia_provider.get_status(),
            "openrouter": openrouter_provider.get_status(),
            "local_llm": llm_stat,
            "circuit_breakers": ai_failover.get_status(),
            "connectivity": conn_stat,
        },
        "models": {
            "primary": settings.GEMINI_MODEL,
            "secondary": settings.GROQ_MODEL,
            "voice_id": settings.FISH_VOICE_ID,
        },
        "languages": ["en"],
    }
