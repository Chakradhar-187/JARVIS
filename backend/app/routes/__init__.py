from .health import router as health_router
from .chat import router as chat_router
from .audio import router as audio_router
from .automation import router as automation_router

__all__ = ["health_router", "chat_router", "audio_router", "automation_router"]
