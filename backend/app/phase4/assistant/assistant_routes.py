"""JARVIS Phase 4 — Personal Assistant API Routes"""
import logging
from fastapi import APIRouter, Depends, HTTPException, Query
from ...security.http_auth import require_control_token
from pydantic import BaseModel
from typing import Optional
from .assistant_service import assistant_service
from ...security.gateway import security_gateway

logger = logging.getLogger("jarvis.assistant.routes")
router = APIRouter(
    prefix="/api/phase4",
    tags=["Phase4-Assistant"],
    dependencies=[Depends(require_control_token)],
)

class ReminderRequest(BaseModel):
    title: str
    due_text: str = ""
    description: str = ""
    recurring: str = "none"

class TaskRequest(BaseModel):
    title: str
    description: str = ""
    category: str = "general"
    priority: str = "normal"
    due_text: str = ""

class NoteRequest(BaseModel):
    title: str
    content: str
    tags: str = ""

def _guard_or_403(action: str, params: dict):
    dec = security_gateway.check_action(action, params, source="rest_phase4_assistant")
    if dec.blocked:
        raise HTTPException(status_code=403, detail=dec.reason)

@router.post("/reminders")
async def create_reminder(req: ReminderRequest):
    _guard_or_403("reminder_create", {"text": req.title, "description": req.description})
    return assistant_service.create_reminder(req.title, req.due_text, description=req.description, recurring=req.recurring)

@router.get("/reminders")
async def list_reminders(include_done: bool = False):
    return assistant_service.list_reminders(include_done)

@router.delete("/reminders/{reminder_id}")
async def delete_reminder(reminder_id: int, approved_id: Optional[str] = Query(None)):
    res = security_gateway.execute_guarded(
        "reminder_delete",
        {"reminder_id": reminder_id},
        lambda: assistant_service.delete_reminder(reminder_id),
        source="rest_phase4_assistant",
        approved_id=approved_id,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("reason") or "Blocked")
    return res

@router.post("/tasks")
async def create_task(req: TaskRequest):
    _guard_or_403("task_create", {"text": req.title, "description": req.description})
    return assistant_service.create_task(req.title, req.description, req.category, req.priority, req.due_text)

@router.get("/tasks")
async def list_tasks(include_done: bool = False, category: Optional[str] = None):
    return assistant_service.list_tasks(include_done, category)

@router.patch("/tasks/{task_id}/complete")
async def complete_task(task_id: int):
    _guard_or_403("task_complete", {"task_id": task_id})
    return assistant_service.complete_task(task_id)

@router.delete("/tasks/{task_id}")
async def delete_task(task_id: int, approved_id: Optional[str] = Query(None)):
    res = security_gateway.execute_guarded(
        "task_delete",
        {"task_id": task_id},
        lambda: assistant_service.delete_task(task_id),
        source="rest_phase4_assistant",
        approved_id=approved_id,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("reason") or "Blocked")
    return res

@router.post("/notes")
async def create_note(req: NoteRequest):
    _guard_or_403("note_create", {"text": req.title, "content": req.content})
    return assistant_service.create_note(req.title, req.content, req.tags)

@router.get("/notes")
async def list_notes():
    return assistant_service.list_notes()

@router.get("/notes/search")
async def search_notes(q: str):
    return assistant_service.search_notes(q)

@router.delete("/notes/{note_id}")
async def delete_note(note_id: int, approved_id: Optional[str] = Query(None)):
    res = security_gateway.execute_guarded(
        "note_delete",
        {"note_id": note_id},
        lambda: assistant_service.delete_note(note_id),
        source="rest_phase4_assistant",
        approved_id=approved_id,
    )
    if res.get("blocked"):
        raise HTTPException(status_code=403, detail=res.get("reason") or "Blocked")
    return res

@router.get("/daily-summary")
async def daily_summary():
    return assistant_service.get_daily_summary()
