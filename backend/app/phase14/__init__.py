"""
JARVIS Phase 14 — Advanced Intelligent Windows Automation & Freefall Integration.

Pure-Python Windows-compatible adaptations inspired by Freefall
(https://github.com/walidboulanouar/freefall, Copyright (c) 2026 Freefall contributors,
MIT License), tightly integrated with JARVIS's existing Phase 5 SecurityGateway,
ApprovalStore, AuditLogger, Emergency Stop, Phase 11 Computer Agent, Phase 12
Document Intelligence, and Phase 13 Change-Based Screen Observer.
"""

from .action_executor import ActionExecutor, action_executor
from .change_gate import ChangeGate, FrameSnapshot, TransitionReport, change_gate
from .intelligent_agent import IntelligentWindowsAgent, intelligent_windows_agent
from .uia_indexer import IndexedElement, UIAIndexer, UIASnapshot, uia_indexer

__all__ = [
    "ActionExecutor",
    "ChangeGate",
    "FrameSnapshot",
    "IndexedElement",
    "IntelligentWindowsAgent",
    "TransitionReport",
    "UIAIndexer",
    "UIASnapshot",
    "action_executor",
    "change_gate",
    "intelligent_windows_agent",
    "uia_indexer",
]
