"""
JARVIS Phase 15 — Final Freefall Integration: Execution Modes & Resource Optimization.

Pure-Python Windows 11 adaptations inspired by Freefall
(https://github.com/walidboulanouar/freefall, Copyright (c) 2026 Freefall contributors,
MIT License):
- Three selectable execution modes preserving Phase 5 SecurityGateway & ApprovalStore:
    1. Autonomous Mode (`autonomous`): executes authorized tasks independently.
    2. Guide Mode (`guide`): observes live masked screen + compact UIA #N and guides
       the user step-by-step without executing side-effecting actions.
    3. Preview Mode (`preview`): explains planned actions, risk tiers, and approval
       requirements before anything runs (dry-run).
"""

from .modes import (
    ExecutionMode,
    ExecutionModeManager,
    VALID_MODES,
    execution_mode_manager,
    get_hardware_optimization_status,
    get_offline_capabilities_matrix,
    guide_user_on_screen,
    is_read_only_action,
    preview_planned_tools,
)

__all__ = [
    "ExecutionMode",
    "ExecutionModeManager",
    "VALID_MODES",
    "execution_mode_manager",
    "get_hardware_optimization_status",
    "get_offline_capabilities_matrix",
    "guide_user_on_screen",
    "is_read_only_action",
    "preview_planned_tools",
]
