from .automation.desktop_init import init_desktop
init_desktop()

import logging
import os
import sys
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
from .phase12.routes import router as phase12_router
from .phase13.routes import router as phase13_router
from .phase14.routes import router as phase14_router
from .phase15.routes import router as phase15_router
from .phase16.routes import router as phase16_router
from .phase17.routes import router as phase17_router
from .phase18.routes import router as phase18_router
from .phase19.routes import router as phase19_router
from .phase21.routes import router as phase21_router
from .phase22.routes import router as phase22_router
from .phase19.telegram_bridge import telegram_bridge
from .phase16.connectivity import connectivity_monitor
from .phase16.desktop_orb import orb_manager
from .phase16.identity import identity_manager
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
    identity_manager.sync_orb_file()
    connectivity_monitor.start()
    in_test_harness = bool(os.getenv("PYTEST_CURRENT_TEST")) or any(
        "pytest" in str(a).lower() or "unittest" in str(a).lower() for a in sys.argv
    )
    if not in_test_harness:
        if telegram_bridge.is_configured and telegram_bridge.is_paired and telegram_bridge._enabled:
            telegram_bridge.start()
    try:
        yield
    finally:
        telegram_bridge.stop()
        connectivity_monitor.stop()
        orb_manager.stop()
        await reminder_scheduler.stop()
        try:
            from .phase13.interruption import global_escape_hook
            global_escape_hook.stop()
        except Exception:
            pass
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
app.include_router(phase12_router)
app.include_router(phase13_router)
app.include_router(phase14_router)
app.include_router(phase15_router)
app.include_router(phase16_router)
app.include_router(phase17_router)
app.include_router(phase18_router)
app.include_router(phase19_router)
app.include_router(phase21_router)
app.include_router(phase22_router)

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
