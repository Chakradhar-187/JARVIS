"""Phase 16 REST API Routes — Dual Identity, Connectivity, Voice Matrix & Floating Orb."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from .connectivity import connectivity_monitor
from .desktop_orb import orb_manager
from .identity import identity_manager
from .voice_engine import dual_voice_engine

router = APIRouter(
    prefix="/api/phase16",
    tags=["Phase 16 Dual Identity & Orb"],
    dependencies=[Depends(require_control_token)],
)


class IdentitySetRequest(BaseModel):
    identity: Literal["jarvis", "ultron"]
    source: str = "ui"


class ConnectivityOverrideRequest(BaseModel):
    mode: Literal["auto", "online", "offline"]


class OrbStateRequest(BaseModel):
    phase: str = Field(..., min_length=1, max_length=32)


class VoicePreviewRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)
    identity: Optional[Literal["jarvis", "ultron"]] = None
    purpose: Literal["intro", "response"] = "response"
    online: Optional[bool] = None
    force_fresh: bool = False


@router.get("/status")
async def get_phase16_status():
    conn = connectivity_monitor.get_status()
    ident = identity_manager.get_status(internet_online=conn["internet_online"])
    return {
        "identity": ident,
        "connectivity": conn,
        "orb": orb_manager.get_status(),
        "voice": dual_voice_engine.get_routing_matrix(),
    }


@router.get("/identity")
async def get_identity():
    return identity_manager.get_status()


@router.post("/identity")
async def set_identity(req: IdentitySetRequest):
    decision = security_gateway.check_action(
        "identity_switch",
        {"identity": req.identity, "source": req.source},
        source="rest_phase16",
    )
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    snap = identity_manager.set_identity(req.identity, source=req.source)
    return {
        "success": True,
        "speech_response": identity_manager.get_switch_confirmation(req.identity),
        **snap,
    }


@router.get("/connectivity")
async def get_connectivity():
    return connectivity_monitor.get_status()


@router.post("/connectivity/override")
async def set_connectivity_override(req: ConnectivityOverrideRequest):
    decision = security_gateway.check_action(
        "connectivity_override",
        {"mode": req.mode},
        source="rest_phase16",
    )
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    conn = connectivity_monitor.set_override(req.mode)
    ident = identity_manager.get_status(internet_online=conn["internet_online"])
    return {"success": True, "connectivity": conn, "identity": ident}


@router.get("/voice/matrix")
async def get_voice_matrix():
    return dual_voice_engine.get_routing_matrix()


@router.post("/voice/preview")
async def preview_voice(req: VoicePreviewRequest):
    res = await dual_voice_engine.synthesize(
        req.text,
        identity=req.identity,
        purpose=req.purpose,
        online=req.online,
        force_fresh=req.force_fresh,
    )
    return Response(content=res.audio_bytes, media_type=res.media_type, headers=res.headers())


@router.get("/orb/status")
async def get_orb_status():
    return orb_manager.get_status()


@router.post("/orb/start")
async def start_orb():
    decision = security_gateway.check_action(
        "orb_control",
        {"op": "start"},
        source="rest_phase16",
    )
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason)
    identity_manager.sync_orb_file()
    return orb_manager.start(
        host="http://127.0.0.1:8000",
        control_token=security_gateway.http_control_token,
    )


@router.post("/orb/stop")
async def stop_orb():
    return orb_manager.stop()


@router.post("/orb/state")
async def update_orb_state(req: OrbStateRequest):
    snap = identity_manager.set_orb_phase(req.phase)
    return {"success": True, "phase": snap["phase"], "orb_color": snap["orb_color"], "hud_color": snap["hud_color"]}
