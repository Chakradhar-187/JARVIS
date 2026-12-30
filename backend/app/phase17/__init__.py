"""
Phase 17: Original OpenUltron Desktop Orb, Personal Voice ID & Fast Command Execution.

Adapts OpenUltron's exact widget_orb WebP animations / neuralOrb.ts WebGL2 shader renderer
and local offline WeSpeaker ResNet34-LM speaker recognition (`src/ultron/voice_id.py`,
Apache License 2.0) alongside a confidence-scored zero-LLM fast command router.
"""

from .fast_router import FastCommandRouter, fast_command_router
from .voice_id import PersonalVoiceID, personal_voice_id

__all__ = [
    "PersonalVoiceID",
    "personal_voice_id",
    "FastCommandRouter",
    "fast_command_router",
]
