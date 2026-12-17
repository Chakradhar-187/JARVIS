from .automation.desktop_init import init_desktop
init_desktop()

import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from .config import settings
from .routes.health import router as health_router
from .routes.chat import router as chat_router
from .routes.audio import router as audio_router
from .routes.automation import router as automation_router
from .phase4.memory.memory_routes import router as memory_router
from .phase4.files.file_routes import router as files_router
from .phase4.assistant.assistant_routes import router as assistant_router
from .phase4.assistant.scheduler import reminder_scheduler
from .phase4.screen.screen_routes import router as screen_router
from .phase6.process_manager import managed_process_manager
from .phase6.routes import router as phase6_dev_router
from .phase7.routes import router as phase7_router
from .phase8.routes import router as phase8_router
from .phase9.routes import router as phase9_router
from .phase10.routes import router as phase10_router
from .phase11.routes import router as phase11_router
from .phase10.lifecycle import lifecycle_manager
from .websocket.manager import manager

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("jarvis.main")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    lock_info = lifecycle_manager.acquire_pid_lock(force=True)
    logger.info("=" * 60)
    logger.info("JARVIS PERSONAL AI DESKTOP ASSISTANT - BACKEND INITIALIZED")
    logger.info(f"Host: {settings.HOST}:{settings.PORT} (PID lock={lock_info.get('current_pid')})")
    logger.info(f"Primary AI: Google Gemini ({settings.GEMINI_MODEL})")
    logger.info(f"Secondary AI: Groq ({settings.GROQ_MODEL})")
    logger.info(f"Personal Voice ID: {settings.FISH_VOICE_ID}")
    logger.info("=" * 60)
    reminder_scheduler.start()
    try:
        yield
    finally:
        await reminder_scheduler.stop()
        try:
            lifecycle_manager.shutdown_cleanup()
        except Exception:
            pass
        try:
            managed_process_manager.stop_all()
        except Exception:
            pass


app = FastAPI(
    title="JARVIS Desktop AI Brain",
    description="Python FastAPI backend powering Gemini, Groq, Fish Audio, and duplex WebSockets.",
    version="2.0.0",
    lifespan=lifespan,
)

# CORS Middleware restricted to local origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount REST endpoints
app.include_router(health_router)
app.include_router(chat_router)
app.include_router(audio_router)
app.include_router(automation_router)
app.include_router(memory_router)
app.include_router(files_router)
app.include_router(assistant_router)
app.include_router(screen_router)
app.include_router(phase6_dev_router)
app.include_router(phase7_router)
app.include_router(phase8_router)
app.include_router(phase9_router)
app.include_router(phase10_router)
app.include_router(phase11_router)

# Mount WebSocket endpoint
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    connected = await manager.connect(websocket)
    if not connected:
        return
    try:
        while True:
            data = await websocket.receive_text()
            await manager.handle_message(websocket, data)
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
        manager.disconnect(websocket)
