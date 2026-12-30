"""JARVIS Phase 10 — Intelligent Model Routing & Complexity Classification.

Adapted in pure Python from OpenJarvis (`Apache License 2.0`):
  - `openjarvis/learning/routing/heuristics.py` -> `ComplexityQueryAnalyzer`, `HeuristicRouter`
  - `openjarvis/learning/routing/learned.py` -> `TraceLearnedPolicy`
  - `openjarvis/learning/routing/policy.py` -> capability/quota-aware decision policy

Routes dynamically across verified available providers (`gemini`, `groq`, optional `ollama`,
and `offline_local`) using task complexity, verified model capability tiers, live
circuit-breaker/quota health, historical `TraceStore` metrics, and adaptive token budgets.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..config import settings

logger = logging.getLogger("jarvis.phase10.router")


@dataclass(frozen=True)
class ModelCapability:
    provider: str           # gemini | groq | ollama | offline_local
    model: str
    tier: str               # strong | balanced | fast | local_small | local_rag
    coding_score: float     # 0.0 - 1.0
    reasoning_score: float  # 0.0 - 1.0
    speed_score: float      # 0.0 - 1.0 (higher = lower latency)
    cost_weight: float      # 0.0 = free/local, higher = heavier quota usage
    supports_tools: bool = True
    supports_vision: bool = False
    min_free_ram_gb: float = 0.0
    max_output_tokens: int = 4096


# Model registry aligned with verified runtime candidates (quota/availability still checked live!)
MODEL_CATALOG: List[ModelCapability] = [
    ModelCapability(
        provider="gemini",
        model="gemini-3-flash-preview",
        tier="strong",
        coding_score=0.90,
        reasoning_score=0.90,
        speed_score=0.58,
        cost_weight=0.55,
        supports_tools=True,
        supports_vision=True,
        max_output_tokens=8192,
    ),
    ModelCapability(
        provider="gemini",
        model="gemini-3.1-flash-lite",
        tier="fast",
        coding_score=0.74,
        reasoning_score=0.74,
        speed_score=0.72,
        cost_weight=0.22,
        supports_tools=True,
        supports_vision=True,
        max_output_tokens=4096,
    ),
    ModelCapability(
        provider="groq",
        model="openai/gpt-oss-120b",
        tier="strong",
        coding_score=0.89,
        reasoning_score=0.90,
        speed_score=0.90,
        cost_weight=0.30,
        supports_tools=True,
        supports_vision=False,
        max_output_tokens=4096,
    ),
    ModelCapability(
        provider="groq",
        model="openai/gpt-oss-20b",
        tier="fast",
        coding_score=0.76,
        reasoning_score=0.78,
        speed_score=0.98,
        cost_weight=0.12,
        supports_tools=True,
        supports_vision=False,
        max_output_tokens=4096,
    ),
    ModelCapability(
        provider="groq",
        model="qwen/qwen3.8-27b",
        tier="balanced",
        coding_score=0.84,
        reasoning_score=0.85,
        speed_score=0.78,
        cost_weight=0.18,
        supports_tools=True,
        supports_vision=False,
        max_output_tokens=4096,
    ),
    ModelCapability(
        provider="local_llama",
        model="qwen2.5-1.5b-instruct-q4_k_m.gguf",
        tier="local_small",
        coding_score=0.52,
        reasoning_score=0.58,
        speed_score=0.62,
        cost_weight=0.0,
        supports_tools=True,
        supports_vision=False,
        min_free_ram_gb=0.25,
        max_output_tokens=1024,
    ),
    ModelCapability(
        provider="ollama",
        model="qwen2.5:1.5b",
        tier="local_small",
        coding_score=0.32,
        reasoning_score=0.36,
        speed_score=0.45,
        cost_weight=0.0,
        supports_tools=False,
        supports_vision=False,
        min_free_ram_gb=1.45,
        max_output_tokens=1024,
    ),
    ModelCapability(
        provider="offline_local",
        model="jarvis-local-fts5",
        tier="local_rag",
        coding_score=0.10,
        reasoning_score=0.22,
        speed_score=0.99,
        cost_weight=0.0,
        supports_tools=False,
        supports_vision=False,
        min_free_ram_gb=0.0,
        max_output_tokens=600,
    ),
]


@dataclass
class QueryComplexityProfile:
    category: str                  # desktop_control | simple_qa | code_engineering | deep_reasoning | summarization | vision | general
    complexity_level: str          # simple | moderate | complex
    complexity_score: float        # 0.0 - 1.0
    requires_strong_reasoning: bool
    requires_coding: bool
    requires_vision: bool
    is_urgent: bool
    word_count: int
    recommended_max_tokens: int
    recommended_max_turns: int
    signals: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ComplexityQueryAnalyzer:
    """Multi-signal complexity analyzer adapted from OpenJarvis ComplexityQueryAnalyzer."""

    _CODE_RE = re.compile(
        r"\b(code|program|script|function|class|algorithm|debug|refactor|typescript|javascript|"
        r"react|vite|fastapi|express|sqlite|sql|api|endpoint|backend|frontend|full[\s\-]*stack|"
        r"html|css|python|c\+\+|java|bst|binary search|compile|pytest|unittest)\b|```",
        re.IGNORECASE,
    )
    _DEEP_REASONING_RE = re.compile(
        r"\b(analy[sz]e|compare|architecture|design|trade[\s\-]?off|prove|derive|evaluate|"
        r"optimize|diagnose|strategy|roadmap|research|investigate|step[\s\-]*by[\s\-]*step|"
        r"why does|how does.*work|audit|security|root cause|theorem|calculus|integral)\b",
        re.IGNORECASE,
    )
    _MULTI_STEP_RE = re.compile(
        r"\b(first|then|after that|and also|build and verify|create.*test|multi[\s\-]*step|"
        r"end[\s\-]*to[\s\-]*end|from scratch|complete application|workflow)\b",
        re.IGNORECASE,
    )
    _SIMPLE_QA_RE = re.compile(
        r"^(what is the time|what time|tell me a joke|hello|hi|hey jarvis|good morning|"
        r"good evening|thank you|thanks|who are you|what is your name|how are you|"
        r"define\s+\w+|capital of\s+\w+|weather in\s+[\w\s]+)\b",
        re.IGNORECASE,
    )
    _DESKTOP_RE = re.compile(
        r"^(open|close|launch|start|play|pause|resume|skip|mute|unmute|lock|set volume|"
        r"set brightness|find file|read email|check whatsapp)\b",
        re.IGNORECASE,
    )
    _URGENT_RE = re.compile(r"\b(quick|quickly|brief|shortly|in one line|fast|tldr)\b", re.IGNORECASE)
    _SUMMARY_RE = re.compile(r"\b(summar[iy][sz]e|digest|tl;?dr|recap|key points|overview)\b", re.IGNORECASE)

    def analyze(
        self,
        query: str,
        *,
        has_image: bool = False,
        history_len: int = 0,
    ) -> QueryComplexityProfile:
        txt = (query or "").strip()
        words = txt.split()
        word_count = len(words)
        signals: List[str] = []

        if has_image:
            signals.append("vision_payload")

        code_hits = len(self._CODE_RE.findall(txt))
        deep_hits = len(self._DEEP_REASONING_RE.findall(txt))
        multi_hits = len(self._MULTI_STEP_RE.findall(txt))
        is_urgent = bool(self._URGENT_RE.search(txt))
        is_summary = bool(self._SUMMARY_RE.search(txt))

        score = 0.15
        if word_count <= 8:
            score += 0.0
        elif word_count <= 25:
            score += 0.12
        elif word_count <= 70:
            score += 0.25
        else:
            score += 0.38
            signals.append(f"long_prompt({word_count}w)")

        if code_hits:
            score += min(0.42, 0.18 * code_hits)
            signals.append(f"code_signals({code_hits})")
        if deep_hits:
            score += min(0.35, 0.14 * deep_hits)
            signals.append(f"reasoning_signals({deep_hits})")
        if multi_hits:
            score += min(0.25, 0.12 * multi_hits)
            signals.append(f"multi_step({multi_hits})")
        if history_len >= 8:
            score += 0.08
            signals.append("deep_context")
        if is_urgent:
            score = max(0.1, score - 0.12)
            signals.append("urgent_brief")

        score = round(min(1.0, max(0.05, score)), 3)

        requires_coding = code_hits > 0
        requires_strong_reasoning = bool(deep_hits >= 1 or multi_hits >= 1 or code_hits >= 2 or word_count >= 50)

        if has_image:
            category = "vision"
        elif self._DESKTOP_RE.search(txt) and code_hits == 0 and deep_hits == 0:
            category = "desktop_control"
            score = min(score, 0.25)
        elif requires_coding:
            category = "code_engineering"
        elif is_summary:
            category = "summarization"
        elif deep_hits >= 1 or multi_hits >= 1:
            category = "deep_reasoning"
        elif self._SIMPLE_QA_RE.search(txt) and word_count <= 14:
            category = "simple_qa"
            score = min(score, 0.22)
        else:
            category = "general"

        if score >= 0.62 or requires_coding and (multi_hits >= 1 or word_count >= 25):
            level = "complex"
            max_toks = 4096 if requires_coding else 2048
            max_turns = getattr(settings, "DEV_AGENT_MAX_TURNS", 72) if requires_coding else 12
        elif score >= 0.34 or category in ("deep_reasoning", "code_engineering", "summarization"):
            level = "moderate"
            max_toks = 2048 if requires_coding else 1200
            max_turns = 28 if requires_coding else 6
        else:
            level = "simple"
            max_toks = 500 if is_urgent or category == "simple_qa" else 900
            max_turns = 4

        return QueryComplexityProfile(
            category=category,
            complexity_level=level,
            complexity_score=score,
            requires_strong_reasoning=requires_strong_reasoning,
            requires_coding=requires_coding,
            requires_vision=has_image,
            is_urgent=is_urgent,
            word_count=word_count,
            recommended_max_tokens=max_toks,
            recommended_max_turns=max_turns,
            signals=signals,
        )


@dataclass
class RoutingDecision:
    selected_provider: str
    selected_model: str
    fallback_chain: List[Dict[str, str]]
    complexity: QueryComplexityProfile
    reason: str
    token_budget: int
    allow_local_fallback: bool
    offline_only: bool
    cached_hit: bool = False
    scores: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["complexity"] = self.complexity.to_dict()
        return d


class IntelligentModelRouter:
    """Combines ComplexityQueryAnalyzer, HeuristicRouter, quota telemetry, and TraceStore learning."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._analyzer = ComplexityQueryAnalyzer()
        # Short TTL deduplication cache for identical repeated idempotent conversational prompts
        self._dedup_cache: Dict[str, Tuple[float, str, str]] = {}
        self._dedup_ttl_sec: float = 25.0
        self._dedup_hits: int = 0
        self._route_counts: Dict[str, int] = {}
        self._probe_cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._probe_ttl_sec: float = 5.0

    def analyze_query(
        self,
        query: str,
        *,
        has_image: bool = False,
        history_len: int = 0,
    ) -> QueryComplexityProfile:
        return self._analyzer.analyze(query, has_image=has_image, history_len=history_len)

    def _live_availability(self) -> Dict[str, Any]:
        from ..services.ai_failover import ai_failover
        from ..services.gemini_service import _DEGRADED_MODELS, gemini_service
        from ..services.groq_service import groq_service
        from ..phase11.local_llm import local_llm_engine
        from .offline import offline_intelligence

        now = time.time()
        offline_forced = local_llm_engine.is_effectively_offline()
        gemini_ready = bool((not offline_forced) and gemini_service.is_available and ai_failover.gemini_breaker.allow_request())
        groq_ready = bool((not offline_forced) and groq_service.is_available and ai_failover.groq_breaker.allow_request())
        nvidia_ready = False
        openrouter_ready = False
        try:
            from ..phase18.free_providers import nvidia_provider, openrouter_provider

            nvidia_ready = bool((not offline_forced) and nvidia_provider.is_available and ai_failover.nvidia_breaker.allow_request())
            openrouter_ready = bool((not offline_forced) and openrouter_provider.is_available and ai_failover.openrouter_breaker.allow_request())
        except Exception:
            pass
        with self._lock:
            cached_probe = self._probe_cache
        if cached_probe and (now - cached_probe[0]) <= self._probe_ttl_sec:
            probe = cached_probe[1]
        else:
            hw = offline_intelligence.get_hardware_profile()
            probe = {
                "free_ram_gb": float(hw.get("ram_available_gb", 0.0)),
                "ollama_models": offline_intelligence.list_ollama_models_cached(),
                "local_llama_ready": local_llm_engine.is_model_available(),
            }
            with self._lock:
                self._probe_cache = (now, probe)

        free_ram_gb = probe["free_ram_gb"]
        ollama_models = probe["ollama_models"]
        local_llama_ready = probe["local_llama_ready"]
        degraded = {m: round(exp - now, 1) for m, exp in _DEGRADED_MODELS.items() if exp > now}

        return {
            "gemini_ready": gemini_ready,
            "groq_ready": groq_ready,
            "nvidia_ready": nvidia_ready,
            "openrouter_ready": openrouter_ready,
            "local_llama_ready": local_llama_ready,
            "ollama_ready": bool(ollama_models),
            "ollama_models": ollama_models,
            "free_ram_gb": free_ram_gb,
            "degraded_models": degraded,
            "offline_mode": offline_forced,
        }

    def _learned_model_bonuses(self) -> Dict[str, Dict[str, Any]]:
        try:
            from .learning import adaptive_learning

            return adaptive_learning.get_model_scorecard()
        except Exception:
            return {}

    def route_query(
        self,
        query: str,
        *,
        preferred_provider: str = "auto",
        has_image: bool = False,
        history_len: int = 0,
        require_tools: bool = False,
    ) -> RoutingDecision:
        profile = self.analyze_query(query, has_image=has_image, history_len=history_len)
        avail = self._live_availability()
        learned = self._learned_model_bonuses()

        candidates: List[ModelCapability] = list(MODEL_CATALOG)
        # Phase 18: Dynamically include verified free-only NVIDIA Nemotron & OpenRouter :free models
        try:
            from ..phase18.free_providers import NVIDIA_FREE_ALLOWLIST, openrouter_provider

            if avail.get("nvidia_ready"):
                for mid, meta in NVIDIA_FREE_ALLOWLIST.items():
                    candidates.append(
                        ModelCapability(
                            provider="nvidia",
                            model=mid,
                            tier=str(meta.get("tier") or "balanced"),
                            coding_score=float(meta.get("coding_score") or 0.80),
                            reasoning_score=float(meta.get("reasoning_score") or 0.82),
                            speed_score=float(meta.get("speed_score") or 0.82),
                            cost_weight=0.0,  # Strictly free tier
                            supports_tools=bool(meta.get("supports_tools", True)),
                            supports_vision=bool(meta.get("supports_vision", False)),
                            max_output_tokens=4096,
                        )
                    )
            if avail.get("openrouter_ready"):
                or_cat = openrouter_provider.get_verified_free_catalog()
                for mid, meta in list(or_cat.items())[:12]:
                    if not mid.endswith(":free"):
                        continue
                    candidates.append(
                        ModelCapability(
                            provider="openrouter",
                            model=mid,
                            tier=str(meta.get("tier") or "balanced"),
                            coding_score=float(meta.get("coding_score") or 0.78),
                            reasoning_score=float(meta.get("reasoning_score") or 0.80),
                            speed_score=float(meta.get("speed_score") or 0.80),
                            cost_weight=0.0,  # Strictly $0.00 :free
                            supports_tools=bool(meta.get("supports_tools", True)),
                            supports_vision=bool(meta.get("supports_vision", False)),
                            max_output_tokens=4096,
                        )
                    )
        except Exception:
            pass
        # Merge any locally discovered Ollama models not statically listed
        known_ollama = {c.model for c in candidates if c.provider == "ollama"}
        for om in avail["ollama_models"]:
            name = str(om.get("name") or "")
            if name and name not in known_ollama:
                size_gb = float(om.get("size_gb") or 1.6)
                candidates.append(
                    ModelCapability(
                        provider="ollama",
                        model=name,
                        tier="local_small",
                        coding_score=0.35 if size_gb <= 2.5 else 0.50,
                        reasoning_score=0.38 if size_gb <= 2.5 else 0.52,
                        speed_score=0.45,
                        cost_weight=0.0,
                        supports_tools=False,
                        supports_vision=False,
                        min_free_ram_gb=max(1.2, round(size_gb * 1.15, 2)),
                        max_output_tokens=1024,
                    )
                )

        pref = (preferred_provider or "auto").strip().lower()
        if pref == "grok":
            pref = "groq"

        scored: List[Tuple[float, ModelCapability, List[str]]] = []
        degraded = avail["degraded_models"]

        for cap in candidates:
            reasons: List[str] = []
            if cap.provider == "gemini" and not avail["gemini_ready"]:
                continue
            if cap.provider == "groq" and not avail["groq_ready"]:
                continue
            if cap.provider == "nvidia" and not avail.get("nvidia_ready"):
                continue
            if cap.provider == "openrouter" and not avail.get("openrouter_ready"):
                continue
            any_cloud_ready = bool(
                avail["gemini_ready"]
                or avail["groq_ready"]
                or avail.get("nvidia_ready")
                or avail.get("openrouter_ready")
            )
            if cap.provider == "local_llama":
                if not avail.get("local_llama_ready"):
                    continue
                if avail["free_ram_gb"] < cap.min_free_ram_gb:
                    continue
                # Prefer strong cloud models when online; select local_llama automatically offline or when requested
                if pref == "local_llama" or not any_cloud_ready:
                    scored.append((82.0, cap, ["local_gguf_offline_active"]))
                    continue
                scored.append((5.0, cap, ["local_gguf_standby"]))
                continue
            if cap.provider == "ollama":
                ollama_names = {m.get("name") for m in avail["ollama_models"]}
                if cap.model not in ollama_names:
                    continue
                # Respect RAM constraints strictly & never force local tiny model onto complex multi-file coding
                if avail["free_ram_gb"] < cap.min_free_ram_gb:
                    continue
                if profile.complexity_level == "complex" and profile.requires_coding:
                    continue
            if cap.provider == "offline_local":
                # Keep deterministic offline engine strictly as ultimate offline safety net
                if any_cloud_ready or avail["ollama_ready"]:
                    base_score = -5.0
                else:
                    base_score = 40.0
                scored.append((base_score, cap, ["offline_safety_net"]))
                continue

            if has_image and not cap.supports_vision:
                continue
            if require_tools and not cap.supports_tools:
                continue

            # Capability vs complexity scoring (capability-aware, never length-only!)
            if profile.complexity_level == "complex":
                val = (cap.coding_score * 48.0) + (cap.reasoning_score * 38.0) + (cap.speed_score * 10.0)
                reasons.append("complex_capability_weighted")
            elif profile.complexity_level == "moderate":
                val = (cap.coding_score * 24.0) + (cap.reasoning_score * 26.0) + (cap.speed_score * 38.0) - (cap.cost_weight * 14.0)
                reasons.append("moderate_balanced")
            else:
                val = (cap.speed_score * 48.0) + (cap.reasoning_score * 18.0) - (cap.cost_weight * 26.0)
                if cap.tier == "fast":
                    val += 6.0
                    reasons.append("fast_tier_priority")
                reasons.append("simple_low_latency_quota_saving")

            if profile.requires_coding:
                val += cap.coding_score * 20.0
            if profile.requires_strong_reasoning:
                val += cap.reasoning_score * 14.0

            # Demotion penalty if currently backed off (429/503/404)
            if cap.model in degraded:
                val -= 60.0
                reasons.append(f"degraded({degraded[cap.model]}s)")

            # Empirical TraceStore learned bonus/penalty [-12, +12]
            l_info = learned.get(cap.model)
            if l_info and l_info.get("samples", 0) >= 2:
                sr = float(l_info.get("success_rate", 1.0))
                delta = round((sr - 0.75) * 32.0, 2)
                delta = max(-12.0, min(12.0, delta))
                val += delta
                reasons.append(f"learned({delta:+.1f},n={l_info['samples']})")

            # Explicit caller preference ("gemini" or "groq" or "local")
            if pref != "auto" and cap.provider == pref:
                val += 18.0
                reasons.append("user_preferred")

            # Align slightly with configured primary/secondary models when healthy
            if cap.model in (settings.GEMINI_MODEL, settings.GROQ_MODEL) and cap.model not in degraded:
                val += 4.0

            scored.append((round(val, 2), cap, reasons))

        scored.sort(key=lambda item: item[0], reverse=True)

        if not scored:
            fallback_cap = MODEL_CATALOG[-1]
            decision = RoutingDecision(
                selected_provider="offline_local",
                selected_model=fallback_cap.model,
                fallback_chain=[{"provider": "offline_local", "model": fallback_cap.model}],
                complexity=profile,
                reason="All cloud and local Ollama providers unavailable; engaging offline local assistant.",
                token_budget=profile.recommended_max_tokens,
                allow_local_fallback=True,
                offline_only=True,
                scores=[],
            )
        else:
            top_score, top_cap, top_reasons = scored[0]
            chain = [{"provider": c.provider, "model": c.model} for _, c, _ in scored[:5]]
            score_table = [
                {
                    "provider": c.provider,
                    "model": c.model,
                    "tier": c.tier,
                    "score": sc,
                    "reasons": rs,
                }
                for sc, c, rs in scored[:6]
            ]
            decision = RoutingDecision(
                selected_provider=top_cap.provider,
                selected_model=top_cap.model,
                fallback_chain=chain,
                complexity=profile,
                reason=f"{profile.complexity_level}/{profile.category}: {', '.join(top_reasons)}",
                token_budget=min(profile.recommended_max_tokens, top_cap.max_output_tokens),
                allow_local_fallback=True,
                offline_only=(top_cap.provider == "offline_local"),
                scores=score_table,
            )

        with self._lock:
            self._route_counts[decision.selected_provider] = self._route_counts.get(decision.selected_provider, 0) + 1

        return decision

    def get_ordered_models_for_task(self, query: str, provider: str = "gemini") -> List[str]:
        """Return ordered model names for `gemini` or `groq` tailored to this query's complexity & live health."""
        decision = self.route_query(query, preferred_provider=provider)
        if provider == "gemini":
            from ..services.gemini_service import get_ordered_models, is_model_hard_skipped
            models = [
                m["model"]
                for m in decision.fallback_chain
                if m["provider"] == "gemini" and not is_model_hard_skipped(m["model"])
            ]
            for fallback in get_ordered_models(settings.GEMINI_MODEL, include_hard_skipped=False):
                if fallback not in models:
                    models.append(fallback)
            return models
        models = [m["model"] for m in decision.fallback_chain if m["provider"] == provider]
        if provider == "groq":
            from ..services.groq_service import GROQ_FALLBACK_MODELS
            for fallback in [settings.GROQ_MODEL, *GROQ_FALLBACK_MODELS]:
                if fallback and fallback not in models:
                    models.append(fallback)
        return models

    def check_response_cache(self, query: str, *, history_len: int = 0) -> Optional[Tuple[str, str]]:
        """Prevent duplicate cloud calls when the exact same informational query is repeated within TTL."""
        q_norm = re.sub(r"\s+", " ", (query or "").strip().lower())
        if not q_norm or len(q_norm) > 220 or history_len > 6:
            return None
        # Never cache time-sensitive or mutating prompts
        if re.search(r"\b(time|now|today|unread|latest|email|weather|whatsapp|open|close|run|build|create)\b", q_norm):
            return None
        key = hashlib.sha256(q_norm.encode("utf-8")).hexdigest()[:16]
        with self._lock:
            entry = self._dedup_cache.get(key)
            if entry and (time.time() - entry[0]) <= self._dedup_ttl_sec:
                self._dedup_hits += 1
                return entry[1], entry[2]
        return None

    def store_response_cache(self, query: str, response: str, provider: str) -> None:
        q_norm = re.sub(r"\s+", " ", (query or "").strip().lower())
        if not q_norm or not response or len(q_norm) > 220:
            return
        if re.search(r"\b(time|now|today|unread|latest|email|weather|whatsapp|open|close|run|build|create)\b", q_norm):
            return
        key = hashlib.sha256(q_norm.encode("utf-8")).hexdigest()[:16]
        with self._lock:
            self._dedup_cache[key] = (time.time(), response, provider)
            if len(self._dedup_cache) > 64:
                oldest = min(self._dedup_cache.items(), key=lambda kv: kv[1][0])[0]
                self._dedup_cache.pop(oldest, None)

    def get_status(self) -> Dict[str, Any]:
        avail = self._live_availability()
        learned = self._learned_model_bonuses()
        with self._lock:
            counts = dict(self._route_counts)
            dedup_hits = self._dedup_hits
        return {
            "availability": avail,
            "route_counts": counts,
            "dedup_cache_hits": dedup_hits,
            "learned_models": learned,
            "catalog_size": len(MODEL_CATALOG),
        }


model_router = IntelligentModelRouter()
