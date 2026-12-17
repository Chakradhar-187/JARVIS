"""JARVIS Phase 10 — Intelligent Model Routing, Offline Intelligence, Adaptive Learning & Lifecycle.

Modular pure-Python adaptation of OpenJarvis (`Apache License 2.0`):
  - `router`: ComplexityQueryAnalyzer, HeuristicRouter, and TraceStore-backed LearnedRouterPolicy
  - `offline`: Hardware-aware Faster-Whisper offline STT, Windows SAPI5 TTS fallback, optional Ollama connector, and local RAG responder
  - `learning`: Safe empirical execution learning, user feedback loop, failure-pattern detector, and ResponseEvaluator integration
  - `lifecycle`: Single-instance PID guard, memory reclaim hooks, clean shutdown, and opt-in Windows Startup manager
"""

from .router import model_router, IntelligentModelRouter, ComplexityQueryAnalyzer
from .offline import offline_intelligence, OfflineIntelligenceManager
from .learning import adaptive_learning, AdaptiveLearningEngine
from .lifecycle import lifecycle_manager, StartupManager, ResourceLifecycleManager

__all__ = [
    "model_router",
    "IntelligentModelRouter",
    "ComplexityQueryAnalyzer",
    "offline_intelligence",
    "OfflineIntelligenceManager",
    "adaptive_learning",
    "AdaptiveLearningEngine",
    "lifecycle_manager",
    "StartupManager",
    "ResourceLifecycleManager",
]
