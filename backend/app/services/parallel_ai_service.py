"""
JARVIS Parallel AI Engine
Executes Google Gemini and Groq LLMs concurrently and independently.
Evaluates both responses using a multi-factor local scoring algorithm
(correctness, relevance, completeness, clarity, latency) and selects the optimal answer.
"""

import asyncio
import time
import re
import logging
from typing import Dict, Any, List, Optional, Tuple
from .gemini_service import gemini_service
from .groq_service import groq_service

logger = logging.getLogger("jarvis.parallel_ai")

class ParallelAIService:
    def __init__(self, request_timeout_sec: float = 15.0):
        self.request_timeout = request_timeout_sec

    def evaluate_response_quality(
        self, prompt: str, text: str, latency_sec: float
    ) -> Tuple[float, List[str]]:
        """
        Lightweight, deterministic local scoring engine (0 to 100 points).
        Evaluates relevance, completeness, formatting, correctness, and speed without an extra LLM call.
        """
        if not text or not text.strip():
            return 0.0, ["Empty response"]

        score = 50.0
        reasons = []
        cleaned = text.strip()
        t_lower = cleaned.lower()

        # 1. Error / Refusal Penalty
        if any(err in t_lower for err in ["429", "resource_exhausted", "quota", "rate limit", "internal server error", "traceback"]):
            score -= 100.0
            reasons.append("Error/Quota failure detected (-100)")
            return max(0.0, score), reasons

        if any(refusal in t_lower for refusal in ["i am unable to", "as an ai language model, i cannot", "i do not have access"]):
            score -= 30.0
            reasons.append("Refusal boilerplate (-30)")

        # 2. Length & Completeness
        char_count = len(cleaned)
        word_count = len(cleaned.split())

        if char_count < 25 or word_count < 5:
            score -= 35.0
            reasons.append("Too short / incomplete (-35)")
        elif 40 <= word_count <= 250:
            score += 20.0
            reasons.append("Ideal conversational length (+20)")
        elif word_count > 250:
            score += 10.0
            reasons.append("Detailed response (+10)")

        # 3. Punctuation / Truncation check
        if cleaned.endswith((".", "!", "?", '"', "'", "```", "sir.")):
            score += 10.0
            reasons.append("Complete sentence ending (+10)")
        else:
            score -= 15.0
            reasons.append("Abrupt truncation (-15)")

        # 4. Prompt Relevance & Keyword Matching
        # Extract significant words from prompt (length >= 4)
        prompt_words = [w.lower() for w in re.findall(r"\b[a-zA-Z]{4,}\b", prompt) if w.lower() not in [
            "what", "when", "where", "which", "explain", "describe", "tell", "please", "about", "could", "would"
        ]]
        if prompt_words:
            matched_keywords = [w for w in set(prompt_words) if w in t_lower]
            keyword_ratio = len(matched_keywords) / len(set(prompt_words))
            relevance_pts = round(keyword_ratio * 15.0, 1)
            score += relevance_pts
            reasons.append(f"Relevance coverage {len(matched_keywords)}/{len(set(prompt_words))} (+{relevance_pts})")

        # 5. JARVIS Persona & Tone
        if any(w in t_lower for w in ["sir", "certainly", "indeed", "here is"]):
            score += 5.0
            reasons.append("Polite persona tone (+5)")

        # 6. Latency Speed Adjustment (up to +10 points for rapid answers)
        if latency_sec > 0:
            speed_pts = max(0.0, round(10.0 - (latency_sec * 1.5), 1))
            score += speed_pts
            reasons.append(f"Speed bonus ({latency_sec:.2f}s: +{speed_pts})")

        return max(0.0, min(100.0, score)), reasons

    async def _fetch_gemini(
        self, prompt: str, history: Optional[List[Dict[str, str]]] = None
    ) -> Dict[str, Any]:
        t0 = time.time()
        if not gemini_service.is_available:
            status = gemini_service.get_status()
            reason = status.get("cooldown_reason") or "Gemini is unavailable or in cooldown."
            return {
                "provider": "gemini",
                "success": False,
                "text": "",
                "latency_sec": 0.0,
                "error": reason,
            }

        try:
            resp = await asyncio.wait_for(
                gemini_service.generate_response(prompt, history),
                timeout=self.request_timeout,
            )
            elapsed = time.time() - t0
            return {
                "provider": "gemini",
                "success": True,
                "text": resp,
                "latency_sec": elapsed,
                "error": None,
            }
        except asyncio.TimeoutError:
            return {
                "provider": "gemini",
                "success": False,
                "text": "",
                "latency_sec": self.request_timeout,
                "error": f"Gemini request timed out after {self.request_timeout}s.",
            }
        except Exception as e:
            elapsed = time.time() - t0
            return {
                "provider": "gemini",
                "success": False,
                "text": "",
                "latency_sec": elapsed,
                "error": str(e),
            }

    async def _fetch_groq(
        self, prompt: str, history: Optional[List[Dict[str, str]]] = None
    ) -> Dict[str, Any]:
        t0 = time.time()
        if not groq_service.is_available:
            return {
                "provider": "groq",
                "success": False,
                "text": "",
                "latency_sec": 0.0,
                "error": "Groq client is not configured or unavailable.",
            }

        try:
            resp = await asyncio.wait_for(
                groq_service.generate_response(prompt, history),
                timeout=self.request_timeout,
            )
            elapsed = time.time() - t0
            return {
                "provider": "groq",
                "success": True,
                "text": resp,
                "latency_sec": elapsed,
                "error": None,
            }
        except asyncio.TimeoutError:
            return {
                "provider": "groq",
                "success": False,
                "text": "",
                "latency_sec": self.request_timeout,
                "error": f"Groq request timed out after {self.request_timeout}s.",
            }
        except Exception as e:
            elapsed = time.time() - t0
            return {
                "provider": "groq",
                "success": False,
                "text": "",
                "latency_sec": elapsed,
                "error": str(e),
            }

    async def generate_parallel_response(
        self, prompt: str, history: Optional[List[Dict[str, str]]] = None
    ) -> Dict[str, Any]:
        """
        Executes Gemini and Groq simultaneously, measures performance,
        scores output quality locally, and selects the superior answer.
        """
        t_global_start = time.time()

        # Launch concurrent execution
        task_gemini = asyncio.create_task(self._fetch_gemini(prompt, history))
        task_groq = asyncio.create_task(self._fetch_groq(prompt, history))

        res_gemini, res_groq = await asyncio.gather(task_gemini, task_groq)
        total_elapsed = time.time() - t_global_start

        # Score responses
        score_gemini, reasons_gemini = self.evaluate_response_quality(
            prompt, res_gemini["text"], res_gemini["latency_sec"]
        ) if res_gemini["success"] else (0.0, [res_gemini.get("error", "Failed")])

        score_groq, reasons_groq = self.evaluate_response_quality(
            prompt, res_groq["text"], res_groq["latency_sec"]
        ) if res_groq["success"] else (0.0, [res_groq.get("error", "Failed")])

        # Selection Decision Logic
        winner_provider = ""
        selection_reason = ""
        final_text = ""

        if res_gemini["success"] and not res_groq["success"]:
            winner_provider = "gemini"
            selection_reason = f"Gemini succeeded while Groq encountered error: {res_groq.get('error')}"
            final_text = res_gemini["text"]

        elif res_groq["success"] and not res_gemini["success"]:
            winner_provider = "groq"
            selection_reason = f"Groq succeeded while Gemini encountered error: {res_gemini.get('error')}"
            final_text = res_groq["text"]

        elif res_gemini["success"] and res_groq["success"]:
            diff = score_gemini - score_groq
            if abs(diff) <= 6.0:
                # Quality is roughly equivalent; choose the faster provider
                if res_groq["latency_sec"] < res_gemini["latency_sec"]:
                    winner_provider = "groq"
                    selection_reason = f"Both responses of comparable quality; selected Groq for lower latency ({res_groq['latency_sec']:.2f}s vs {res_gemini['latency_sec']:.2f}s)."
                    final_text = res_groq["text"]
                else:
                    winner_provider = "gemini"
                    selection_reason = f"Both responses of comparable quality; selected Gemini for lower latency ({res_gemini['latency_sec']:.2f}s vs {res_groq['latency_sec']:.2f}s)."
                    final_text = res_gemini["text"]
            elif score_gemini > score_groq:
                winner_provider = "gemini"
                selection_reason = f"Gemini scored higher quality ({score_gemini:.1f} pts vs {score_groq:.1f} pts)."
                final_text = res_gemini["text"]
            else:
                winner_provider = "groq"
                selection_reason = f"Groq scored higher quality ({score_groq:.1f} pts vs {score_gemini:.1f} pts)."
                final_text = res_groq["text"]

        else:
            winner_provider = "none"
            selection_reason = f"Both AI providers failed. Gemini: {res_gemini.get('error')} | Groq: {res_groq.get('error')}"
            final_text = "I apologize, sir, but both neural providers are currently unavailable. Systems are standing by."

        logger.info(
            f"Parallel AI turn complete in {total_elapsed:.2f}s. Winner: {winner_provider}. "
            f"[Gemini: {score_gemini:.1f}pts ({res_gemini['latency_sec']:.2f}s) | Groq: {score_groq:.1f}pts ({res_groq['latency_sec']:.2f}s)]"
        )

        return {
            "success": winner_provider != "none",
            "selected_provider": winner_provider,
            "response": final_text,
            "selection_reason": selection_reason,
            "total_latency_sec": total_elapsed,
            "gemini": {
                "success": res_gemini["success"],
                "response": res_gemini["text"],
                "latency_sec": res_gemini["latency_sec"],
                "score": score_gemini,
                "reasons": reasons_gemini,
                "error": res_gemini.get("error"),
            },
            "groq": {
                "success": res_groq["success"],
                "response": res_groq["text"],
                "latency_sec": res_groq["latency_sec"],
                "score": score_groq,
                "reasons": reasons_groq,
                "error": res_groq.get("error"),
            },
        }

parallel_ai_service = ParallelAIService()
