"""
JARVIS Phase 4: Advanced AI Intelligence - Response Evaluator
Modular evaluation engine for multi-provider parallel AI responses (Gemini & Groq).
Calculates deterministic multi-factor quality scores without requiring extra LLM calls.
"""

import re
from typing import Dict, Any, List, Tuple, Optional


class ResponseEvaluator:
    """
    Evaluates response quality across multiple dimensions:
    - Error / Refusal suppression
    - Formatting & structure (markdown, punctuation, completion)
    - Query relevance & semantic coverage
    - Conciseness & persona alignment
    - Speed / Latency efficiency
    """

    ERROR_PATTERNS = [
        "429", "resource_exhausted", "quota", "rate limit",
        "internal server error", "traceback", "exception occurred",
        "service unavailable", "api key invalid", "authentication failed"
    ]

    REFUSAL_PATTERNS = [
        "i am unable to", "as an ai language model", "as a language model",
        "i cannot access", "i do not have access", "i am not able to",
        "as an artificial intelligence", "my knowledge cutoff"
    ]

    PERSONA_MARKERS = ["sir", "certainly", "right away", "systems online", "at your service", "jarvis"]

    def score_response(
        self, query: str, text: str, latency_sec: float = 0.0
    ) -> Tuple[float, List[str]]:
        """
        Calculates a quality score from 0.0 to 100.0 with explanatory breakdown.
        """
        if not text or not text.strip():
            return 0.0, ["Empty or null response (-100)"]

        score = 50.0
        reasons = []
        cleaned = text.strip()
        t_lower = cleaned.lower()

        # 1. Critical Errors
        for err in self.ERROR_PATTERNS:
            if err in t_lower:
                return 0.0, [f"Error/Quota failure detected ({err}) (-100)"]

        # 2. Refusal Boilerplate
        for ref in self.REFUSAL_PATTERNS:
            if ref in t_lower:
                score -= 30.0
                reasons.append(f"Refusal boilerplate detected ({ref}) (-30)")
                break

        # 3. Completeness & Length
        words = cleaned.split()
        word_count = len(words)
        char_count = len(cleaned)

        if word_count < 4 or char_count < 15:
            score -= 35.0
            reasons.append("Response excessively brief or incomplete (-35)")
        elif 30 <= word_count <= 250:
            score += 20.0
            reasons.append(f"Optimal conversational length ({word_count} words) (+20)")
        elif 250 < word_count <= 600:
            score += 15.0
            reasons.append(f"Comprehensive detailed response ({word_count} words) (+15)")
        else:
            score += 5.0
            reasons.append(f"Extended response ({word_count} words) (+5)")

        # 4. Punctuation & Sentence Completion
        if cleaned.endswith((".", "!", "?", '"', "'", "```", "sir.")):
            score += 10.0
            reasons.append("Proper sentence termination (+10)")
        else:
            score -= 15.0
            reasons.append("Incomplete sentence or abrupt cut-off (-15)")

        # 5. Query Relevance
        if query and query.strip():
            q_keywords = [
                w.lower() for w in re.findall(r"\b[a-zA-Z]{3,}\b", query)
                if w.lower() not in {"what", "when", "where", "which", "explain", "describe",
                                     "tell", "please", "about", "could", "would", "how", "the", "and"}
            ]
            if q_keywords:
                matched = [k for k in set(q_keywords) if k in t_lower]
                ratio = len(matched) / len(set(q_keywords))
                pts = round(ratio * 15.0, 1)
                score += pts
                reasons.append(f"Relevance coverage {len(matched)}/{len(set(q_keywords))} (+{pts})")

        # 6. Formatting & Markdown Quality
        if "```" in cleaned or ("\n-" in cleaned) or ("\n*" in cleaned) or ("\n1." in cleaned):
            score += 5.0
            reasons.append("Structured formatting / code blocks detected (+5)")

        # 7. Persona & Tone Alignment
        if any(marker in t_lower for marker in self.PERSONA_MARKERS):
            score += 5.0
            reasons.append("JARVIS persona markers detected (+5)")

        # 8. Speed / Latency Factor
        if latency_sec > 0:
            latency_bonus = max(0.0, round(10.0 - (latency_sec * 1.5), 1))
            score += latency_bonus
            reasons.append(f"Latency bonus ({latency_sec:.2f}s) (+{latency_bonus})")

        final_score = max(0.0, min(100.0, score))
        return round(final_score, 1), reasons

    def select_best(
        self,
        query: str,
        res_a: Dict[str, Any],
        res_b: Dict[str, Any],
        name_a: str = "gemini",
        name_b: str = "groq"
    ) -> Dict[str, Any]:
        """
        Evaluates two candidate responses and selects the superior output.
        """
        success_a = res_a.get("success", False) and bool(res_a.get("text", "").strip())
        success_b = res_b.get("success", False) and bool(res_b.get("text", "").strip())

        if success_a and not success_b:
            return {
                "winner": name_a,
                "text": res_a.get("text", ""),
                "score": 75.0,
                "reason": f"{name_a.capitalize()} succeeded while {name_b} failed: {res_b.get('error', 'Unknown')}"
            }
        if success_b and not success_a:
            return {
                "winner": name_b,
                "text": res_b.get("text", ""),
                "score": 75.0,
                "reason": f"{name_b.capitalize()} succeeded while {name_a} failed: {res_a.get('error', 'Unknown')}"
            }
        if not success_a and not success_b:
            return {
                "winner": "none",
                "text": "I apologize, sir, but both AI providers are currently unavailable.",
                "score": 0.0,
                "reason": "Both providers returned errors or empty text"
            }

        score_a, reasons_a = self.score_response(
            query, res_a.get("text", ""), res_a.get("latency_sec", 0.0)
        )
        score_b, reasons_b = self.score_response(
            query, res_b.get("text", ""), res_b.get("latency_sec", 0.0)
        )

        diff = score_a - score_b
        lat_a = res_a.get("latency_sec", 0.0)
        lat_b = res_b.get("latency_sec", 0.0)

        # Comparable quality: prefer lower latency
        if abs(diff) <= 6.0:
            if lat_b > 0 and lat_b < lat_a:
                winner = name_b
                reason = f"Comparable quality ({score_b} vs {score_a}); {name_b} won on lower latency ({lat_b:.2f}s vs {lat_a:.2f}s)"
                text = res_b.get("text", "")
            else:
                winner = name_a
                reason = f"Comparable quality ({score_a} vs {score_b}); {name_a} won on latency ({lat_a:.2f}s vs {lat_b:.2f}s)"
                text = res_a.get("text", "")
        elif score_a > score_b:
            winner = name_a
            reason = f"{name_a.capitalize()} scored higher quality ({score_a} vs {score_b} pts)"
            text = res_a.get("text", "")
        else:
            winner = name_b
            reason = f"{name_b.capitalize()} scored higher quality ({score_b} vs {score_a} pts)"
            text = res_b.get("text", "")

        return {
            "winner": winner,
            "text": text,
            "score_a": score_a,
            "score_b": score_b,
            "reasons_a": reasons_a,
            "reasons_b": reasons_b,
            "reason": reason
        }


response_evaluator = ResponseEvaluator()
