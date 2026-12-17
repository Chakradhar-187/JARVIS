"""JARVIS Phase 4 — Screen Intelligence API Routes"""
import logging
from fastapi import APIRouter, Depends
from ...security.http_auth import require_control_token
from pydantic import BaseModel
from .screen_service import screen_service

logger = logging.getLogger("jarvis.screen.routes")
router = APIRouter(
    prefix="/api/phase4/screen",
    tags=["Phase4-Screen"],
    dependencies=[Depends(require_control_token)],
)

class AnalyzeRequest(BaseModel):
    question: str = ""

@router.get("/context")
async def get_context():
    return screen_service.get_active_context()

@router.post("/capture")
async def capture_screenshot():
    return screen_service.capture_screenshot()

@router.post("/extract-text")
async def extract_text():
    return screen_service.extract_text_from_screen()

@router.post("/analyze")
async def analyze_screen(req: AnalyzeRequest):
    return screen_service.prepare_for_ai_analysis(req.question)
