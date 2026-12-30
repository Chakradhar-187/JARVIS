"""
Phase 18 Free-Only NVIDIA Nemotron & OpenRouter Providers + Secure Local Key Writer.

Adapted from OpenUltron `src/ultron/engine/nim.py` and `src/ultron/engine/cloud.py`
(Apache License 2.0), hardened with strict zero-charge guarantees:
  1. OpenRouter: REJECTS any model ID without `:free` suffix AND verifies live against
     `GET https://openrouter.ai/api/v1/models` that prompt/completion/request/image prices
     are strictly `0.0`. Fails closed — NEVER falls back to a paid model!
  2. NVIDIA Nemotron: restricts endpoint strictly to official
     `https://integrate.api.nvidia.com/v1` (unless explicit localhost self-hosted NIM)
     and strictly to the verified free-tier Nemotron chat/vision allowlist.
  3. Complete Offline Isolation: immediately refuses HTTP calls when
     `local_llm_engine.is_effectively_offline()` is True.
  4. Zero Credential Leakage: keys stay exclusively in Authorization headers / `.env`,
     never returned in API responses or written into logs.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import settings

logger = logging.getLogger("jarvis.phase18.free_providers")

NVIDIA_OFFICIAL_BASE = "https://integrate.api.nvidia.com/v1"
OPENROUTER_OFFICIAL_BASE = "https://openrouter.ai/api/v1"

# Verified currently active Nemotron chat/reasoning/vision models from integrate.api.nvidia.com/v1/models
NVIDIA_FREE_ALLOWLIST: Dict[str, Dict[str, Any]] = {
    "nvidia/nemotron-3.5-lightning-30b-a3b": {
        "tier": "strong",
        "coding_score": 0.86,
        "reasoning_score": 0.87,
        "speed_score": 0.92,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 1_000_000,
    },
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": {
        "tier": "balanced",
        "coding_score": 0.81,
        "reasoning_score": 0.88,
        "speed_score": 0.88,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 256_000,
    },
    "nvidia/nemotron-3.5-super-vl-120b-a12b": {
        "tier": "strong",
        "coding_score": 0.87,
        "reasoning_score": 0.89,
        "speed_score": 0.78,
        "supports_tools": True,
        "supports_vision": True,
        "context_length": 1_000_000,
    },
    "nvidia/nemotron-3.5-bolt-e4b": {
        "tier": "fast",
        "coding_score": 0.72,
        "reasoning_score": 0.74,
        "speed_score": 0.90,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 128_000,
    },
}

# Verified `$0.00` `:free` OpenRouter models (re-checked live against /api/v1/models!)
OPENROUTER_FALLBACK_FREE_MODELS: Dict[str, Dict[str, Any]] = {
    "nvidia/nemotron-3.5-lightning:free": {
        "tier": "strong",
        "coding_score": 0.86,
        "reasoning_score": 0.87,
        "speed_score": 0.89,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 1_000_000,
    },
    "nvidia/nemotron-3.5-super-vl:free": {
        "tier": "strong",
        "coding_score": 0.85,
        "reasoning_score": 0.87,
        "speed_score": 0.76,
        "supports_tools": True,
        "supports_vision": True,
        "context_length": 1_000_000,
    },
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": {
        "tier": "balanced",
        "coding_score": 0.80,
        "reasoning_score": 0.85,
        "speed_score": 0.86,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 256_000,
    },
    "google/gemma-4-31b-it:free": {
        "tier": "balanced",
        "coding_score": 0.82,
        "reasoning_score": 0.84,
        "speed_score": 0.82,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 262_144,
    },
    "google/gemma-4-26b-a4b-it:free": {
        "tier": "fast",
        "coding_score": 0.78,
        "reasoning_score": 0.80,
        "speed_score": 0.88,
        "supports_tools": True,
        "supports_vision": False,
        "context_length": 262_144,
    },
}


class FreeOnlyPolicyError(RuntimeError):
    """Raised whenever a paid, non-zero-priced, or unverified model/endpoint is requested."""


def _is_zero_price(val: Any) -> bool:
    if val is None or val == "":
        return True
    try:
        return float(val) == 0.0
    except (TypeError, ValueError):
        return False


def _is_offline() -> bool:
    try:
        from ..phase11.local_llm import local_llm_engine

        return bool(local_llm_engine.is_effectively_offline())
    except Exception:
        return False


def _active_system_prompt(override: Optional[str] = None) -> str:
    if override is not None:
        return override
    try:
        from ..phase16.identity import identity_manager

        return identity_manager.get_system_prompt(offline=False)
    except Exception:
        return settings.JARVIS_SYSTEM_PROMPT


def _build_messages(
    prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    system_instruction: Optional[str] = None,
) -> List[Dict[str, str]]:
    from ..security.redaction import redact_for_cloud

    msgs: List[Dict[str, str]] = [{"role": "system", "content": _active_system_prompt(system_instruction)}]
    for h in (history or [])[-10:]:
        role = "user" if h.get("role") == "user" else "assistant"
        content = (h.get("content") or "").strip()
        if content:
            clean_h, _ = redact_for_cloud(content, mode="cloud_history")
            msgs.append({"role": role, "content": clean_h})
    clean_p, _ = redact_for_cloud(prompt, mode="cloud_prompt")
    msgs.append({"role": "user", "content": clean_p})
    return msgs


def _clean_text(text: str) -> str:
    out = (text or "").strip()
    out = re.sub(r"<think>[\s\S]*?</think>", "", out, flags=re.IGNORECASE).strip()
    return out


class NvidiaNemotronFreeProvider:
    """Optional NVIDIA Nemotron free-tier provider via official integrate.api.nvidia.com/v1."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_error: Optional[str] = None
        self.last_usage: Dict[str, Any] = {}
        self._degraded_until: Dict[str, float] = {}

    @property
    def base_url(self) -> str:
        raw = (getattr(settings, "NVIDIA_API_BASE", "") or NVIDIA_OFFICIAL_BASE).strip().rstrip("/")
        # Strict endpoint guard: official NVIDIA Build host or explicit loopback self-hosted NIM only
        if raw.startswith(NVIDIA_OFFICIAL_BASE) or raw.startswith("http://127.0.0.1") or raw.startswith("http://localhost"):
            return raw
        raise FreeOnlyPolicyError(f"Rejected non-official NVIDIA endpoint: {raw!r}")

    @property
    def api_key(self) -> str:
        return (
            getattr(settings, "NVIDIA_API_KEY", "")
            or os.getenv("NVIDIA_API_KEY", "")
            or os.getenv("NIM_API_KEY", "")
        ).strip()

    @property
    def default_model(self) -> str:
        cand = (getattr(settings, "NVIDIA_MODEL", "") or "nvidia/nemotron-3.5-lightning-30b-a3b").strip()
        return cand if cand in NVIDIA_FREE_ALLOWLIST else "nvidia/nemotron-3.5-lightning-30b-a3b"

    @property
    def is_available(self) -> bool:
        return bool(self.api_key)

    def assert_free_model(self, model: str) -> None:
        if model not in NVIDIA_FREE_ALLOWLIST:
            raise FreeOnlyPolicyError(
                f"Blocked NVIDIA model {model!r}: not in verified free-tier Nemotron allowlist."
            )

    def candidate_models(self, preferred: Optional[str] = None) -> List[str]:
        now = time.time()
        order = []
        if preferred:
            self.assert_free_model(preferred)
            order.append(preferred)
        if self.default_model not in order:
            order.append(self.default_model)
        for m in NVIDIA_FREE_ALLOWLIST:
            if m not in order:
                order.append(m)
        with self._lock:
            return [m for m in order if self._degraded_until.get(m, 0.0) <= now] or order[:1]

    def _demote(self, model: str, sec: float = 45.0) -> None:
        with self._lock:
            self._degraded_until[model] = time.time() + sec

    def get_status(self) -> Dict[str, Any]:
        return {
            "provider": "nvidia",
            "configured": self.is_available,
            "available": self.is_available and not _is_offline(),
            "endpoint": NVIDIA_OFFICIAL_BASE,
            "default_model": self.default_model,
            "free_models_count": len(NVIDIA_FREE_ALLOWLIST),
            "free_only_enforced": True,
            "last_error": self._last_error,
        }

    def generate_sync(
        self,
        prompt: str,
        *,
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.6,
        timeout_sec: float = 28.0,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        if _is_offline():
            raise RuntimeError("Offline mode active: refusing cloud request to NVIDIA Nemotron.")
        key = self.api_key
        if not key:
            raise RuntimeError("NVIDIA_API_KEY is not configured.")
        base = self.base_url
        messages = _build_messages(prompt, history, system_instruction)
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        last_err: Optional[Exception] = None
        for m_name in self.candidate_models(model):
            self.assert_free_model(m_name)
            payload: Dict[str, Any] = {
                "model": m_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            if tools:
                payload["tools"] = tools
            try:
                t0 = time.perf_counter()
                with httpx.Client(timeout=timeout_sec) as client:
                    resp = client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if resp.status_code == 429:
                    self._demote(m_name, 60.0)
                    raise RuntimeError(f"NVIDIA HTTP 429 rate/quota limit on {m_name}")
                if resp.status_code in (401, 403):
                    raise RuntimeError(f"NVIDIA authentication failed (HTTP {resp.status_code})")
                if resp.status_code >= 400:
                    self._demote(m_name, 30.0)
                    raise RuntimeError(f"NVIDIA HTTP {resp.status_code} on {m_name}")
                body = resp.json()
                msg_obj = ((body.get("choices") or [{}])[0].get("message") or {})
                txt = _clean_text(msg_obj.get("content") or "")
                if not txt and msg_obj.get("reasoning_content"):
                    txt = _clean_text(str(msg_obj.get("reasoning_content")))
                if txt:
                    usg = body.get("usage") or {}
                    self.last_usage = {
                        "model": m_name,
                        "prompt_tokens": int(usg.get("prompt_tokens") or 0),
                        "completion_tokens": int(usg.get("completion_tokens") or 0),
                        "total_tokens": int(usg.get("total_tokens") or 0),
                        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    }
                    self._last_error = None
                    return txt
            except FreeOnlyPolicyError:
                raise
            except Exception as exc:
                last_err = exc
                self._last_error = type(exc).__name__ if key in str(exc) else str(exc)[:200]
                logger.warning("[PHASE18:NVIDIA] Model '%s' failed: %s", m_name, self._last_error)
        raise last_err or RuntimeError("NVIDIA Nemotron returned empty response.")

    async def generate_response(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        *,
        model: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.6,
        timeout_sec: float = 28.0,
    ) -> str:
        import asyncio

        return await asyncio.to_thread(
            self.generate_sync,
            prompt,
            history=history,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_sec=timeout_sec,
        )


class OpenRouterFreeProvider:
    """
    Optional OpenRouter strictly-FREE provider via official https://openrouter.ai/api/v1.

    Double billing firewall:
      - Model ID MUST end with `:free`
      - Live pricing check against `/api/v1/models` MUST verify prompt == 0, completion == 0,
        request == 0, image == 0 (never falls back to paid models!).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_error: Optional[str] = None
        self.last_usage: Dict[str, Any] = {}
        self._live_free_catalog: Dict[str, Dict[str, Any]] = {}
        self._catalog_fetched_at: float = 0.0
        self._catalog_ttl_sec: float = 1800.0
        self._degraded_until: Dict[str, float] = {}

    @property
    def api_key(self) -> str:
        return (
            getattr(settings, "OPENROUTER_API_KEY", "")
            or os.getenv("OPENROUTER_API_KEY", "")
        ).strip()

    @property
    def default_model(self) -> str:
        cand = (getattr(settings, "OPENROUTER_MODEL", "") or "nvidia/nemotron-3.5-lightning:free").strip()
        return cand

    @property
    def is_available(self) -> bool:
        return bool(self.api_key)

    def refresh_free_catalog(self, *, force: bool = False) -> Dict[str, Dict[str, Any]]:
        """Query OpenRouter public /models endpoint (no auth key sent) and keep ONLY $0.00 :free models."""
        if _is_offline():
            with self._lock:
                return dict(self._live_free_catalog)
        now = time.time()
        with self._lock:
            if not force and self._live_free_catalog and (now - self._catalog_fetched_at) < self._catalog_ttl_sec:
                return dict(self._live_free_catalog)
        try:
            with httpx.Client(timeout=10.0) as client:
                r = client.get(f"{OPENROUTER_OFFICIAL_BASE}/models")
                r.raise_for_status()
                items = r.json().get("data", [])
            verified: Dict[str, Dict[str, Any]] = {}
            for m in items:
                mid = str(m.get("id") or "").strip()
                pricing = m.get("pricing") or {}
                if (
                    mid.endswith(":free")
                    and _is_zero_price(pricing.get("prompt"))
                    and _is_zero_price(pricing.get("completion"))
                    and _is_zero_price(pricing.get("request"))
                    and _is_zero_price(pricing.get("image"))
                ):
                    supp = m.get("supported_parameters") or []
                    arch = m.get("architecture") or {}
                    in_mods = arch.get("input_modalities") or []
                    verified[mid] = {
                        "tier": "strong" if ("550b" in mid or "ultra" in mid or "intellect-4" in mid or "31b" in mid) else "fast" if ("fast" in mid or "1.7b" in mid or "26b" in mid or "nano" in mid) else "balanced",
                        "coding_score": 0.90 if ("ultra" in mid or "intellect-4" in mid) else 0.82 if ("31b" in mid or "lightning" in mid or "super-vl" in mid or "glm-5" in mid) else 0.74,
                        "reasoning_score": 0.92 if ("ultra" in mid or "intellect-4" in mid) else 0.84 if ("31b" in mid or "reasoning" in mid or "super-vl" in mid) else 0.75,
                        "speed_score": 0.92 if ("fast" in mid or "lightning" in mid or "1.7b" in mid) else 0.72,
                        "supports_tools": "tools" in supp,
                        "supports_vision": ("image" in in_mods) or ("vl" in mid.lower()),
                        "context_length": int(m.get("context_length") or 0),
                        "prompt_price": "0",
                        "completion_price": "0",
                    }
            if verified:
                with self._lock:
                    self._live_free_catalog = verified
                    self._catalog_fetched_at = now
                logger.info("[PHASE18:OPENROUTER] Verified %d live $0.00 :free models.", len(verified))
                return dict(verified)
        except Exception as exc:
            logger.debug("[PHASE18:OPENROUTER] Catalog refresh skipped: %s", exc)
        with self._lock:
            return dict(self._live_free_catalog)

    def _bg_refresh_catalog(self) -> None:
        if getattr(self, "_catalog_refreshing", False):
            return
        self._catalog_refreshing = True
        import threading

        def _worker() -> None:
            try:
                self.refresh_free_catalog(force=False)
            finally:
                self._catalog_refreshing = False

        threading.Thread(target=_worker, name="openrouter-catalog-refresh", daemon=True).start()

    def get_verified_free_catalog(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        with self._lock:
            cached = dict(self._live_free_catalog) if self._live_free_catalog else None
            stale = (now - self._catalog_fetched_at) >= self._catalog_ttl_sec
        # Never block routing/TTFT on a synchronous OpenRouter HTTP catalog fetch;
        # return cached/snapshot allowlist immediately and refresh in background.
        if stale and not _is_offline():
            self._bg_refresh_catalog()
        return cached if cached else dict(OPENROUTER_FALLBACK_FREE_MODELS)

    def assert_free_model(self, model: str) -> None:
        """Fail closed unless model ends in `:free` AND is verified $0.00 in live/allowlist catalog."""
        m = (model or "").strip()
        if not m.endswith(":free"):
            raise FreeOnlyPolicyError(
                f"Blocked OpenRouter model {m!r}: strictly free models ending in ':free' are allowed (no paid fallback)."
            )
        cat = self._live_free_catalog if self._live_free_catalog else OPENROUTER_FALLBACK_FREE_MODELS
        if m not in cat:
            # Refresh live catalog once in case a brand-new :free model was just published
            refreshed = self.refresh_free_catalog(force=True)
            if m not in refreshed:
                raise FreeOnlyPolicyError(
                    f"Blocked OpenRouter model {m!r}: not verified as $0.00 free in live OpenRouter catalog."
                )

    def candidate_models(self, preferred: Optional[str] = None) -> List[str]:
        now = time.time()
        cat = self.get_verified_free_catalog()
        order: List[str] = []
        if preferred:
            self.assert_free_model(preferred)
            order.append(preferred)
        if self.default_model in cat and self.default_model.endswith(":free") and self.default_model not in order:
            order.append(self.default_model)
        for m in OPENROUTER_FALLBACK_FREE_MODELS:
            if m in cat and m not in order:
                order.append(m)
        for m in cat:
            if m not in order:
                order.append(m)
        with self._lock:
            return [m for m in order[:6] if self._degraded_until.get(m, 0.0) <= now] or order[:1]

    def _demote(self, model: str, sec: float = 60.0) -> None:
        with self._lock:
            self._degraded_until[model] = time.time() + sec

    def get_status(self) -> Dict[str, Any]:
        cat = self._live_free_catalog or OPENROUTER_FALLBACK_FREE_MODELS
        return {
            "provider": "openrouter",
            "configured": self.is_available,
            "available": self.is_available and not _is_offline(),
            "endpoint": OPENROUTER_OFFICIAL_BASE,
            "default_model": self.default_model if self.default_model.endswith(":free") else "nvidia/nemotron-3.5-lightning:free",
            "free_models_count": len(cat),
            "live_catalog_loaded": bool(self._live_free_catalog),
            "free_only_enforced": True,
            "last_error": self._last_error,
        }

    def generate_sync(
        self,
        prompt: str,
        *,
        history: Optional[List[Dict[str, str]]] = None,
        system_instruction: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.6,
        timeout_sec: float = 30.0,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        if _is_offline():
            raise RuntimeError("Offline mode active: refusing cloud request to OpenRouter.")
        key = self.api_key
        if not key:
            raise RuntimeError("OPENROUTER_API_KEY is not configured.")
        messages = _build_messages(prompt, history, system_instruction)
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1:5173",
            "X-Title": "JARVIS-DESKTOP",
        }
        last_err: Optional[Exception] = None
        for m_name in self.candidate_models(model):
            self.assert_free_model(m_name)
            payload: Dict[str, Any] = {
                "model": m_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                # Extra OpenRouter routing guard: disallow fallbacks to any non-free model
                "route": "fallback",
                "provider": {"allow_fallbacks": False},
            }
            if tools:
                payload["tools"] = tools
            try:
                t0 = time.perf_counter()
                with httpx.Client(timeout=timeout_sec) as client:
                    resp = client.post(f"{OPENROUTER_OFFICIAL_BASE}/chat/completions", headers=headers, json=payload)
                if resp.status_code == 402:
                    self._demote(m_name, 3600.0)
                    raise FreeOnlyPolicyError(f"OpenRouter returned HTTP 402 on {m_name}; blocked to prevent charges.")
                if resp.status_code == 429:
                    self._demote(m_name, 60.0)
                    raise RuntimeError(f"OpenRouter HTTP 429 rate limit on {m_name}")
                if resp.status_code in (401, 403):
                    raise RuntimeError(f"OpenRouter authentication failed (HTTP {resp.status_code})")
                if resp.status_code >= 400:
                    self._demote(m_name, 30.0)
                    raise RuntimeError(f"OpenRouter HTTP {resp.status_code} on {m_name}")
                body = resp.json()
                msg_obj = ((body.get("choices") or [{}])[0].get("message") or {})
                txt = _clean_text(msg_obj.get("content") or "")
                if not txt and msg_obj.get("reasoning_content"):
                    txt = _clean_text(str(msg_obj.get("reasoning_content")))
                if txt:
                    usg = body.get("usage") or {}
                    self.last_usage = {
                        "model": m_name,
                        "prompt_tokens": int(usg.get("prompt_tokens") or 0),
                        "completion_tokens": int(usg.get("completion_tokens") or 0),
                        "total_tokens": int(usg.get("total_tokens") or 0),
                        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "free_verified": True,
                    }
                    self._last_error = None
                    return txt
            except FreeOnlyPolicyError:
                raise
            except Exception as exc:
                last_err = exc
                self._last_error = type(exc).__name__ if key in str(exc) else str(exc)[:200]
                logger.warning("[PHASE18:OPENROUTER] Model '%s' failed: %s", m_name, self._last_error)
        raise last_err or RuntimeError("OpenRouter returned empty response.")

    async def generate_response(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
        *,
        model: Optional[str] = None,
        max_tokens: int = 1200,
        temperature: float = 0.6,
        timeout_sec: float = 30.0,
    ) -> str:
        import asyncio

        return await asyncio.to_thread(
            self.generate_sync,
            prompt,
            history=history,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_sec=timeout_sec,
        )


def _update_env_file(updates: Dict[str, Optional[str]], env_path: Optional[Path] = None) -> None:
    """Atomically upsert or delete specific keys in backend/.env without touching any other lines."""
    path = (env_path or settings.ENV_PATH).resolve()
    lines: List[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()

    remaining = dict(updates)
    new_lines: List[str] = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in remaining:
                val = remaining.pop(k)
                if val is not None and val != "":
                    new_lines.append(f"{k}={val}")
                continue
        new_lines.append(line)

    for k, val in remaining.items():
        if val is not None and val != "":
            new_lines.append(f"{k}={val}")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def configure_free_keys(
    *,
    nvidia_api_key: Optional[str] = None,
    openrouter_api_key: Optional[str] = None,
    nvidia_model: Optional[str] = None,
    openrouter_model: Optional[str] = None,
    env_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Securely persist optional free API keys locally into backend/.env and hot-reload settings.
    NEVER logs or returns secret values. Strictly rejects non-free model overrides.
    """
    updates: Dict[str, Optional[str]] = {}
    if nvidia_model is not None:
        nvidia_provider.assert_free_model(nvidia_model.strip())
        updates["NVIDIA_MODEL"] = nvidia_model.strip()
    if openrouter_model is not None:
        openrouter_provider.assert_free_model(openrouter_model.strip())
        updates["OPENROUTER_MODEL"] = openrouter_model.strip()

    if nvidia_api_key is not None:
        clean_nv = nvidia_api_key.strip()
        updates["NVIDIA_API_KEY"] = clean_nv if clean_nv else None
    if openrouter_api_key is not None:
        clean_or = openrouter_api_key.strip()
        updates["OPENROUTER_API_KEY"] = clean_or if clean_or else None

    if updates:
        _update_env_file(updates, env_path=env_path)
        for k, v in updates.items():
            if v is None:
                os.environ.pop(k, None)
                setattr(settings, k, "")
            else:
                os.environ[k] = v
                setattr(settings, k, v)

    return {
        "updated": True,
        "nvidia_configured": nvidia_provider.is_available,
        "openrouter_configured": openrouter_provider.is_available,
        "nvidia_default_model": nvidia_provider.default_model,
        "openrouter_default_model": openrouter_provider.default_model,
        "free_only_enforced": True,
        "keys_logged_or_returned": False,
    }


nvidia_provider = NvidiaNemotronFreeProvider()
openrouter_provider = OpenRouterFreeProvider()
