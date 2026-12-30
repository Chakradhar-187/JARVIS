"""Phase 18 REST Routes — Free NVIDIA Nemotron & OpenRouter Management (zero key exposure)."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.http_auth import require_control_token
from ..security.types import SecurityEventType
from .free_providers import (
    FreeOnlyPolicyError,
    NVIDIA_FREE_ALLOWLIST,
    configure_free_keys,
    nvidia_provider,
    openrouter_provider,
)

router = APIRouter(
    prefix="/api/phase18",
    tags=["Phase 18 Free AI Providers"],
    dependencies=[Depends(require_control_token)],
)


class KeyConfigRequest(BaseModel):
    nvidia_api_key: Optional[str] = None
    openrouter_api_key: Optional[str] = None
    nvidia_model: Optional[str] = None
    openrouter_model: Optional[str] = None


class RoutePreviewRequest(BaseModel):
    query: str
    preferred_provider: str = "auto"
    has_image: bool = False
    require_tools: bool = False


class LivePingRequest(BaseModel):
    provider: Literal["nvidia", "openrouter"]


@router.get("/status")
async def get_phase18_status():
    from ..phase11.local_llm import local_llm_engine
    from ..services.ai_failover import ai_failover

    return {
        "offline_mode": local_llm_engine.is_effectively_offline(),
        "free_only_policy": True,
        "paid_fallback_allowed": False,
        "telegram_implemented": False,
        "providers": {
            "nvidia": nvidia_provider.get_status(),
            "openrouter": openrouter_provider.get_status(),
        },
        "breakers": ai_failover.get_status(),
    }


@router.get("/models/free")
async def list_free_models(refresh: bool = False):
    or_cat = openrouter_provider.refresh_free_catalog(force=refresh) if refresh else openrouter_provider.get_verified_free_catalog()
    return {
        "free_only_enforced": True,
        "nvidia_nemotron": NVIDIA_FREE_ALLOWLIST,
        "openrouter_free": or_cat,
    }


@router.post("/keys")
async def set_free_keys(req: KeyConfigRequest):
    dec = security_gateway.check_action("provider_key_manage", {"op": "configure_free_keys"}, source="rest_phase18")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    try:
        res = configure_free_keys(
            nvidia_api_key=req.nvidia_api_key,
            openrouter_api_key=req.openrouter_api_key,
            nvidia_model=req.nvidia_model,
            openrouter_model=req.openrouter_model,
        )
        # Audit ONLY presence booleans — NEVER raw key values!
        audit_logger.log_event(
            SecurityEventType.ACTION_ALLOWED,
            source="rest_phase18",
            action="provider_key_manage",
            status="configured",
            content_preview=f"nvidia={res['nvidia_configured']} openrouter={res['openrouter_configured']}",
            action_taken="saved_local_env",
        )
        return res
    except FreeOnlyPolicyError as fpe:
        raise HTTPException(status_code=400, detail=str(fpe))


@router.delete("/keys/{provider}")
async def remove_free_key(provider: Literal["nvidia", "openrouter"]):
    dec = security_gateway.check_action("provider_key_manage", {"op": f"remove_{provider}"}, source="rest_phase18")
    if not dec.allowed:
        raise HTTPException(status_code=403, detail=dec.reason)
    if provider == "nvidia":
        return configure_free_keys(nvidia_api_key="")
    return configure_free_keys(openrouter_api_key="")


@router.post("/route/preview")
async def preview_route(req: RoutePreviewRequest):
    from ..phase10.router import model_router

    decision = model_router.route_query(
        req.query,
        preferred_provider=req.preferred_provider,
        has_image=req.has_image,
        require_tools=req.require_tools,
    )
    return decision.to_dict()


@router.post("/test-live")
async def test_live_free_provider(req: LivePingRequest):
    from ..phase11.local_llm import local_llm_engine

    if local_llm_engine.is_effectively_offline():
        return {"live": False, "provider": req.provider, "reason": "offline_mode_active"}
    prov = nvidia_provider if req.provider == "nvidia" else openrouter_provider
    if not prov.is_available:
        return {"live": False, "provider": req.provider, "reason": "api_key_not_configured"}
    try:
        ans = await prov.generate_response(
            "Reply with exactly: OK",
            max_tokens=16,
            temperature=0.0,
            timeout_sec=20.0,
        )
        return {
            "live": True,
            "provider": req.provider,
            "model": prov.last_usage.get("model"),
            "latency_ms": prov.last_usage.get("latency_ms"),
            "free_verified": True,
            "response_preview": ans[:60],
        }
    except Exception as exc:
        return {
            "live": False,
            "provider": req.provider,
            "reason": type(exc).__name__ if prov.api_key in str(exc) else str(exc)[:180],
        }
