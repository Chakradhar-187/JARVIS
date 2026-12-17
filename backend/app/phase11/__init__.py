"""JARVIS Phase 11 — Autonomous Browser Agent, General-Purpose Computer Control & Offline AI.

Modules:
  - `local_llm`: Offline `llama-cpp-python` + Qwen2.5-1.5B-Instruct Q4_K_M engine with
    RAM-aware auto-unloading, offline tool calling, planning, RAG chat & document analysis
  - `browser_agent`: General-purpose Playwright accessibility/DOM + visual browser agent
  - `computer_agent`: General-purpose Windows UIA + RapidOCR + Win32 + mouse/keyboard agent
  - `routes`: Control-token authenticated REST API under `/api/phase11/*`
"""

from .local_llm import local_llm_engine, LocalLLMEngine
from .browser_agent import browser_agent, AutonomousBrowserAgent
from .computer_agent import computer_agent, WindowsComputerAgent

__all__ = [
    "local_llm_engine",
    "LocalLLMEngine",
    "browser_agent",
    "AutonomousBrowserAgent",
    "computer_agent",
    "WindowsComputerAgent",
]
