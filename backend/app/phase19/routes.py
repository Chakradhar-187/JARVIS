"""Phase 19 REST Endpoints — Secure Telegram Pairing, Control & Lifecycle (zero token exposure)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from ..security.types import SecurityEventType
from .telegram_bridge import telegram_bridge

router = APIRouter(
    prefix="/api/phase19/telegram",
    tags=["Phase 19 Secure Telegram Bridge"],
    dependencies=[Depends(require_control_token)],
)


class TokenRequest(BaseModel):
    bot_token: str = Field(..., min_length=10, max_length=120)


class PairingRequest(BaseModel):
    user_id: int
    chat_id: int
    enabled: bool = True
    reply_with_voice: bool = True


class RemoteControlRequest(BaseModel):
    enabled: bool


@router.get("/status")
async def get_telegram_status():
    return telegram_bridge.get_status()


@router.post("/token")
async def set_telegram_token(req: TokenRequest):
    dec = security_gateway.check_action("telegram_manage", {"op": "set_token"}, source="rest_phase19")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    st = telegram_bridge.save_bot_token(req.bot_token)
    audit_logger.log_event(
        SecurityEventType.ACTION_ALLOWED,
        source="rest_phase19",
        action="telegram_manage",
        status="token_saved",
        content_preview="configured=True (value redacted)",
        action_taken="saved_local_env",
    )
    return st


@router.post("/pairing")
async def set_pairing(req: PairingRequest):
    dec = security_gateway.check_action("telegram_manage", {"op": "pair"}, source="rest_phase19")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return telegram_bridge.configure_pairing(
        user_id=req.user_id,
        chat_id=req.chat_id,
        enabled=req.enabled,
        reply_with_voice=req.reply_with_voice,
    )


@router.delete("/pairing")
async def clear_pairing():
    dec = security_gateway.check_action("telegram_manage", {"op": "unpair"}, source="rest_phase19")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return telegram_bridge.clear_pairing()


@router.post("/remote-control")
async def set_remote_control(req: RemoteControlRequest):
    dec = security_gateway.check_action("telegram_manage", {"op": f"remote_{req.enabled}"}, source="rest_phase19")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return telegram_bridge.configure_pairing(remote_control_enabled=req.enabled)


@router.post("/start")
async def start_telegram():
    dec = security_gateway.check_action("telegram_manage", {"op": "start"}, source="rest_phase19")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    return telegram_bridge.start()


@router.post("/stop")
async def stop_telegram():
    return telegram_bridge.stop()
