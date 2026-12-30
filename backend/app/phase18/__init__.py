"""
Phase 18: Optional Free-Only NVIDIA Nemotron & OpenRouter AI Integration.

Extends JARVIS-DESKTOP's existing Gemini / Groq / Local Qwen router with two optional,
strictly zero-charge cloud providers adapted from OpenUltron's `nim.py` & `cloud.py`
patterns (Apache License 2.0):
  - NVIDIA Nemotron via official Build/NIM API (`https://integrate.api.nvidia.com/v1`)
  - OpenRouter via official API (`https://openrouter.ai/api/v1`), enforcing `:free` suffix
    AND live `$0.00` prompt/completion pricing verification.
"""

from .free_providers import (
    FreeOnlyPolicyError,
    NVIDIA_FREE_ALLOWLIST,
    OPENROUTER_FALLBACK_FREE_MODELS,
    NvidiaNemotronFreeProvider,
    OpenRouterFreeProvider,
    configure_free_keys,
    nvidia_provider,
    openrouter_provider,
)

__all__ = [
    "FreeOnlyPolicyError",
    "NVIDIA_FREE_ALLOWLIST",
    "OPENROUTER_FALLBACK_FREE_MODELS",
    "NvidiaNemotronFreeProvider",
    "OpenRouterFreeProvider",
    "nvidia_provider",
    "openrouter_provider",
    "configure_free_keys",
]
