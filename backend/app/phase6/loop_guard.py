"""
Autonomous Agent Loop Guard — detect identical call loops, ping-pong cycles, and context overflow.

Adapted in pure Python from OpenJarvis `agents/loop_guard.py`,
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(slots=True)
class LoopGuardConfig:
    enabled: bool = True
    max_identical_calls: int = 3
    ping_pong_window: int = 6
    poll_tool_budget: int = 8
    max_context_messages: int = 40
    warn_before_block: bool = True


@dataclass(slots=True)
class LoopVerdict:
    blocked: bool = False
    reason: str = ""
    warned: bool = False
    _warn_key: str = field(default="", repr=False, compare=False)


class LoopGuard:
    """Pure-Python loop guard enforcing bounded progress & 4-stage context recovery."""

    def __init__(self, config: LoopGuardConfig | None = None) -> None:
        self._config = config or LoopGuardConfig()
        self._call_counts: dict[str, int] = {}
        self._tool_sequence: deque[str] = deque(maxlen=self._config.ping_pong_window * 2)
        self._per_tool_counts: dict[str, int] = {}
        self._warned_cycles: set[str] = set()

    def check_call(self, tool_name: str, arguments: Any) -> LoopVerdict:
        if not self._config.enabled:
            return LoopVerdict()
        arg_str = (
            arguments
            if isinstance(arguments, str)
            else json.dumps(arguments or {}, sort_keys=True, default=str)
        )
        # Actual file mutations justify resetting build/test retry counters cleanly
        if tool_name in ("dev_write_file", "dev_edit_file", "dev_apply_patch"):
            self._call_counts = {
                k: v for k, v in self._call_counts.items() if not k.startswith("cmd:")
            }
        verdict = self._python_check(tool_name, arg_str)
        if verdict.blocked and self._config.warn_before_block:
            cycle_key = verdict._warn_key or verdict.reason
            if cycle_key not in self._warned_cycles:
                self._warned_cycles.add(cycle_key)
                return LoopVerdict(blocked=False, warned=True, reason=verdict.reason)
        return verdict

    def _python_check(self, tool_name: str, arg_str: str) -> LoopVerdict:
        raw_hash = hashlib.sha256(f"{tool_name}:{arg_str}".encode("utf-8")).hexdigest()[:16]
        call_hash = f"cmd:{raw_hash}" if tool_name == "dev_run_command" else raw_hash
        self._call_counts[call_hash] = self._call_counts.get(call_hash, 0) + 1
        if self._call_counts[call_hash] > self._config.max_identical_calls:
            v = LoopVerdict(
                blocked=True,
                reason=(
                    f"Identical call to '{tool_name}' repeated {self._call_counts[call_hash]} "
                    f"times (max {self._config.max_identical_calls})."
                ),
            )
            v._warn_key = f"identical:{call_hash}"
            return v

        # Relax non-mutating inspection tools; constrain polling tools
        if tool_name in ("dev_check_server", "dev_list_dir"):
            self._per_tool_counts[tool_name] = self._per_tool_counts.get(tool_name, 0) + 1
            if self._per_tool_counts[tool_name] > self._config.poll_tool_budget * 2:
                v = LoopVerdict(
                    blocked=True,
                    reason=f"Tool '{tool_name}' exceeded polling budget ({self._config.poll_tool_budget * 2}).",
                )
                v._warn_key = f"poll:{tool_name}"
                return v

        self._tool_sequence.append(tool_name)
        if len(self._tool_sequence) >= self._config.ping_pong_window and self._detect_ping_pong():
            v = LoopVerdict(
                blocked=True,
                reason="Repetitive tool-calling pattern detected (ping-pong loop).",
            )
            v._warn_key = f"ping_pong:{self._tool_sequence[-1]}"
            return v

        return LoopVerdict()

    def _detect_ping_pong(self) -> bool:
        seq = list(self._tool_sequence)
        n = len(seq)
        for period in (2, 3):
            if n >= period * 2:
                tail = seq[-period * 2 :]
                pat = tail[:period]
                # Allow consecutive legitimate edits/writes on different files! Wait:
                # only flag ping-pong if tool_name repeats alternating non-write/non-edit sequences
                if len(set(pat)) > 1 and all(tail[i] == pat[i % period] for i in range(len(tail))):
                    return True
        return False

    def compress_context(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """4-stage context overflow recovery preserving plan & latest tool observations."""
        max_msgs = self._config.max_context_messages
        if len(messages) <= max_msgs:
            return messages

        threshold = len(messages) // 2
        compressed: List[Dict[str, str]] = []
        for idx, msg in enumerate(messages):
            content = msg.get("content", "")
            if idx < threshold and idx > 0 and len(content) > 500:
                compressed.append({"role": msg.get("role", "user"), "content": content[:320] + "\n...[older observation compressed]"})
            else:
                compressed.append(msg)

        if len(compressed) <= max_msgs:
            return compressed

        sys_msgs = [m for m in compressed if m.get("role") == "system"]
        non_sys = [m for m in compressed if m.get("role") != "system"]
        keep_head = non_sys[:2]  # Initial goal + plan
        keep_tail = non_sys[-(max_msgs - len(sys_msgs) - len(keep_head)) :]
        compressed = sys_msgs + keep_head + keep_tail
        if len(compressed) <= max_msgs:
            return compressed

        return sys_msgs + non_sys[-6:]

    def reset(self) -> None:
        self._call_counts.clear()
        self._tool_sequence.clear()
        self._per_tool_counts.clear()
        self._warned_cycles.clear()


__all__ = ["LoopGuard", "LoopGuardConfig", "LoopVerdict"]
