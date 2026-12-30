"""Phase 21: Adaptive Performance Optimization, Audio Device Routing & Unified Control Routes."""

from .audio_devices import audio_device_manager
from .perf_manager import perf_manager

__all__ = ["perf_manager", "audio_device_manager"]
