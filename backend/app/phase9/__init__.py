"""
JARVIS Phase 9 — Persistent Agents, Scheduled Tasks, Autonomous Deep Research & Proactive Intelligence.

Adapted in pure Python from OpenJarvis (`Apache License 2.0`):
  - `AgentScheduler` & checkpointed persistent execution -> `scheduler.py`
  - `DeepResearchAgent` & web/credibility/contradiction tools -> `deep_research.py`
  - `ProactiveAgent`, quiet-hours notification queue & Fish Audio -> `proactive.py`
  - `OperativeAgent` & bounded multi-agent delegation -> `coordinator.py`
  - Governed FastAPI endpoints (`/api/phase9/*`) -> `routes.py`
"""

from .scheduler import persistent_scheduler, parse_natural_schedule
from .deep_research import deep_research_agent
from .proactive import proactive_assistant
from .coordinator import multi_agent_coordinator

__all__ = [
    "persistent_scheduler",
    "parse_natural_schedule",
    "deep_research_agent",
    "proactive_assistant",
    "multi_agent_coordinator",
]
