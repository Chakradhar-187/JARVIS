"""
Phase 16: JARVIS-ULTRON Dual Identity, Floating Desktop Orb & Voice Reliability.

Adapts selected persona, voice DSP, and floating always-on-top desktop orb concepts
from OpenUltron (https://github.com/codeWithNitish01/OpenUltron, Apache License 2.0)
into JARVIS-DESKTOP's single shared backend, security gateway, and UI architecture.
"""

from .connectivity import ConnectivityMonitor, connectivity_monitor
from .desktop_orb import OrbManager, compute_orb_colors, orb_manager
from .identity import (
    IDENTITY_JARVIS,
    IDENTITY_ULTRON,
    VALID_IDENTITIES,
    IdentityManager,
    identity_manager,
)
from .voice_engine import DualVoiceEngine, VoiceSynthesisResult, apply_ultron_fx, dual_voice_engine

__all__ = [
    "IDENTITY_JARVIS",
    "IDENTITY_ULTRON",
    "VALID_IDENTITIES",
    "IdentityManager",
    "identity_manager",
    "ConnectivityMonitor",
    "connectivity_monitor",
    "DualVoiceEngine",
    "VoiceSynthesisResult",
    "apply_ultron_fx",
    "dual_voice_engine",
    "OrbManager",
    "orb_manager",
    "compute_orb_colors",
]
