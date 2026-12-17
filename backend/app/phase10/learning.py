"""JARVIS Phase 10 — Adaptive Learning & Empirical Execution Optimization.

Adapted modularly in pure Python from OpenJarvis (`Apache License 2.0`):
  - `openjarvis/learning/` -> empirical TraceStore aggregation, model success ranking,
    failure-pattern detection, reusable execution strategies, user feedback loop, and
    lightweight `ResponseEvaluator` scoring.
  - Zero uncontrolled self-modifying code, zero model weight mutation, zero heavy RL deps.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import settings
from ..phase4.intelligence.response_evaluator import response_evaluator
from ..phase8.trace_store import trace_store
from ..security.redaction import strip_credentials

logger = logging.getLogger("jarvis.phase10.learning")

PHASE10_DB_PATH = str((Path(settings.DATA_DIR) / "jarvis_phase10.db").resolve())

_FAILURE_RULES = [
    ("quota_rate_limit", re.compile(r"(429|resource_exhausted|quota|rate limit|rpd|tpd)", re.I)),
    ("timeout_deadline", re.compile(r"(504|deadline_exceeded|timed out|timeout|503|unavailable)", re.I)),
    ("tool_json_error", re.compile(r"(json|schema|parse|unexpected argument|invalid tool)", re.I)),
    ("security_policy", re.compile(r"(blocked|denied|appcontainer|unauthorized|emergency stop)", re.I)),
    ("windows_lock", re.compile(r"(access is denied|being used by another process|permissionerror)", re.I)),
]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AdaptiveLearningEngine:
    """Empirical TraceStore-backed learning, user feedback & strategy optimization."""

    def __init__(self, db_path: str = PHASE10_DB_PATH) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._init_done = False

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        self._ensure_schema(conn)
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if self._init_done:
            return
        with self._lock:
            if self._init_done:
                return
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_feedback (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id        TEXT NOT NULL DEFAULT '',
                    query           TEXT NOT NULL DEFAULT '',
                    response_preview TEXT NOT NULL DEFAULT '',
                    provider        TEXT NOT NULL DEFAULT '',
                    model           TEXT NOT NULL DEFAULT '',
                    rating          INTEGER NOT NULL,
                    comment         TEXT NOT NULL DEFAULT '',
                    created_at      TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_scores (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id        TEXT NOT NULL DEFAULT '',
                    category        TEXT NOT NULL DEFAULT 'general',
                    provider        TEXT NOT NULL DEFAULT '',
                    model           TEXT NOT NULL DEFAULT '',
                    quality_score   REAL NOT NULL,
                    reasons_json    TEXT NOT NULL DEFAULT '[]',
                    latency_sec     REAL NOT NULL DEFAULT 0.0,
                    created_at      TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_hints (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_category   TEXT NOT NULL,
                    strategy_key    TEXT NOT NULL UNIQUE,
                    hint_text       TEXT NOT NULL,
                    success_count   INTEGER NOT NULL DEFAULT 1,
                    failure_count   INTEGER NOT NULL DEFAULT 0,
                    avg_tokens      REAL NOT NULL DEFAULT 0.0,
                    avg_latency_ms  REAL NOT NULL DEFAULT 0.0,
                    updated_at      TEXT NOT NULL
                )
                """
            )
            conn.commit()
            self._init_done = True

    def record_interaction_eval(
        self,
        *,
        query: str,
        response_text: str,
        provider: str,
        model: str,
        latency_sec: float,
        category: str = "general",
        trace_id: str = "",
        tokens_used: int = 0,
        succeeded: bool = True,
    ) -> Dict[str, Any]:
        """Evaluate response quality via Phase 4 `ResponseEvaluator` and log empirical outcome."""
        q_score, reasons = response_evaluator.score_response(query, response_text, latency_sec)
        safe_prov = strip_credentials(provider or "unknown")[:48]
        safe_model = strip_credentials(model or safe_prov)[:80]
        safe_cat = re.sub(r"[^a-z0-9_]", "_", (category or "general").lower())[:40]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO eval_scores(
                        trace_id, category, provider, model, quality_score, reasons_json, latency_sec, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trace_id[:40],
                        safe_cat,
                        safe_prov,
                        safe_model,
                        round(float(q_score), 2),
                        json.dumps(reasons[:6]),
                        round(float(latency_sec), 3),
                        _utc_iso(),
                    ),
                )
                if succeeded and q_score >= 65.0:
                    s_key = f"{safe_cat}::{safe_model}"
                    hint = (
                        f"Model {safe_model} ({safe_prov}) succeeds cleanly for '{safe_cat}' tasks "
                        f"(quality {q_score:.0f}/100, {latency_sec:.1f}s)."
                    )
                    existing = conn.execute(
                        "SELECT id, success_count, avg_tokens, avg_latency_ms FROM strategy_hints WHERE strategy_key=?",
                        (s_key,),
                    ).fetchone()
                    lat_ms = max(1.0, latency_sec * 1000.0)
                    if existing:
                        n = int(existing["success_count"]) + 1
                        new_tok = ((float(existing["avg_tokens"]) * (n - 1)) + float(tokens_used)) / n
                        new_lat = ((float(existing["avg_latency_ms"]) * (n - 1)) + lat_ms) / n
                        conn.execute(
                            """
                            UPDATE strategy_hints
                            SET success_count=?, avg_tokens=?, avg_latency_ms=?, hint_text=?, updated_at=?
                            WHERE id=?
                            """,
                            (n, round(new_tok, 1), round(new_lat, 1), hint, _utc_iso(), existing["id"]),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO strategy_hints(
                                task_category, strategy_key, hint_text, success_count, failure_count,
                                avg_tokens, avg_latency_ms, updated_at
                            ) VALUES (?, ?, ?, 1, 0, ?, ?, ?)
                            """,
                            (safe_cat, s_key, hint, float(tokens_used), round(lat_ms, 1), _utc_iso()),
                        )
                conn.commit()
            finally:
                conn.close()
        return {"quality_score": round(q_score, 2), "reasons": reasons}

    def record_user_feedback(
        self,
        *,
        rating: int,
        trace_id: str = "",
        query: str = "",
        response_preview: str = "",
        provider: str = "",
        model: str = "",
        comment: str = "",
    ) -> Dict[str, Any]:
        """Store explicit +1/-1 user feedback and update learned model strategy signals."""
        norm_rating = 1 if rating > 0 else (-1 if rating < 0 else 0)
        safe_q = strip_credentials((query or "")[:300])
        safe_resp = strip_credentials((response_preview or "")[:400])
        safe_comment = strip_credentials((comment or "")[:300])
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO user_feedback(
                        trace_id, query, response_preview, provider, model, rating, comment, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trace_id[:40],
                        safe_q,
                        safe_resp,
                        (provider or "")[:48],
                        (model or "")[:80],
                        norm_rating,
                        safe_comment,
                        _utc_iso(),
                    ),
                )
                fid = int(cur.lastrowid)
                if model:
                    s_key = f"feedback::{model[:60]}"
                    hint = (
                        f"User feedback preference for {model}: "
                        + ("positively rated" if norm_rating > 0 else "downvoted — prefer alternatives")
                    )
                    row = conn.execute(
                        "SELECT id, success_count, failure_count FROM strategy_hints WHERE strategy_key=?",
                        (s_key,),
                    ).fetchone()
                    if row:
                        sc = int(row["success_count"]) + (1 if norm_rating > 0 else 0)
                        fc = int(row["failure_count"]) + (1 if norm_rating < 0 else 0)
                        conn.execute(
                            "UPDATE strategy_hints SET success_count=?, failure_count=?, hint_text=?, updated_at=? WHERE id=?",
                            (sc, fc, hint, _utc_iso(), row["id"]),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO strategy_hints(
                                task_category, strategy_key, hint_text, success_count, failure_count, updated_at
                            ) VALUES ('feedback', ?, ?, ?, ?, ?)
                            """,
                            (
                                s_key,
                                hint,
                                1 if norm_rating > 0 else 0,
                                1 if norm_rating < 0 else 0,
                                _utc_iso(),
                            ),
                        )
                conn.commit()
            finally:
                conn.close()
        return {"success": True, "feedback_id": fid, "rating": norm_rating}

    def get_model_scorecard(self) -> Dict[str, Dict[str, Any]]:
        """Aggregate empirical success rate, latency, eval quality & feedback per model."""
        cards: Dict[str, Dict[str, Any]] = {}
        try:
            summary = trace_store.get_telemetry_summary()
            # Count recent trace failures per model_name for empirical success rate
            fail_by_model: Dict[str, int] = {}
            for tr in trace_store.list_traces(limit=200):
                m_key = str(tr.get("model") or tr.get("provider") or "").strip()
                if m_key and str(tr.get("status") or "").lower() in ("failed", "error"):
                    fail_by_model[m_key] = fail_by_model.get(m_key, 0) + 1

            for row in summary.get("models") or []:
                model = str(row.get("model_name") or row.get("provider") or "").strip()
                if not model:
                    continue
                cnt = int(row.get("calls") or 0)
                errs = min(cnt, int(fail_by_model.get(model, 0)))
                sr = max(0.0, min(1.0, (cnt - errs) / max(1, cnt)))
                cards[model] = {
                    "samples": cnt,
                    "failures": errs,
                    "success_rate": round(sr, 3),
                    "avg_latency_ms": round(float(row.get("avg_latency_ms") or 0.0), 1),
                    "total_tokens": int(row.get("total_tokens") or 0),
                    "user_net_rating": 0,
                    "avg_eval_score": None,
                }
        except Exception as exc:
            logger.debug("TraceStore scorecard aggregation skipped: %s", exc)

        with self._lock:
            conn = self._connect()
            try:
                for row in conn.execute(
                    "SELECT model, COUNT(*) AS n, AVG(quality_score) AS avg_q FROM eval_scores WHERE model != '' GROUP BY model"
                ).fetchall():
                    m = str(row["model"])
                    entry = cards.setdefault(
                        m,
                        {
                            "samples": 0,
                            "failures": 0,
                            "success_rate": 0.9,
                            "avg_latency_ms": 0.0,
                            "total_tokens": 0,
                            "user_net_rating": 0,
                            "avg_eval_score": None,
                        },
                    )
                    entry["avg_eval_score"] = round(float(row["avg_q"] or 0.0), 1)
                    if entry["samples"] == 0:
                        entry["samples"] = int(row["n"])
                        entry["success_rate"] = round(min(1.0, max(0.2, float(row["avg_q"] or 70.0) / 100.0)), 3)

                for row in conn.execute(
                    "SELECT model, SUM(rating) AS net_r, COUNT(*) AS fn FROM user_feedback WHERE model != '' GROUP BY model"
                ).fetchall():
                    m = str(row["model"])
                    if m in cards:
                        net_r = int(row["net_r"] or 0)
                        cards[m]["user_net_rating"] = net_r
                        # Gently nudge empirical success score by user preference (bounded +/- 0.12)
                        adj = max(-0.12, min(0.12, net_r * 0.04))
                        cards[m]["success_rate"] = round(max(0.05, min(1.0, cards[m]["success_rate"] + adj)), 3)
            finally:
                conn.close()
        return cards

    def detect_failure_patterns(self, limit: int = 120) -> List[Dict[str, Any]]:
        """Analyze recent failed traces/steps in TraceStore and classify recurring failure modes."""
        counts: Dict[str, Dict[str, Any]] = {}
        try:
            recent = trace_store.list_traces(limit=limit)
            for t in recent:
                if str(t.get("status") or "").lower() not in ("failed", "error"):
                    continue
                blob = f"{t.get('response_preview', '')} {t.get('metadata_json', '')}"
                matched = False
                for p_name, p_re in _FAILURE_RULES:
                    if p_re.search(blob):
                        bucket = counts.setdefault(p_name, {"pattern": p_name, "count": 0, "sample": ""})
                        bucket["count"] += 1
                        if not bucket["sample"]:
                            bucket["sample"] = strip_credentials(str(t.get("response_preview") or ""))[:140]
                        matched = True
                if not matched:
                    bucket = counts.setdefault("other_runtime_error", {"pattern": "other_runtime_error", "count": 0, "sample": ""})
                    bucket["count"] += 1
                    if not bucket["sample"]:
                        bucket["sample"] = strip_credentials(str(t.get("response_preview") or ""))[:140]
        except Exception:
            pass
        return sorted(counts.values(), key=lambda x: x["count"], reverse=True)

    def get_strategy_context(self, category: str = "general", limit: int = 3) -> str:
        """Return safe verified execution hints for `category` (no arbitrary code injection)."""
        safe_cat = re.sub(r"[^a-z0-9_]", "_", (category or "general").lower())[:40]
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT hint_text, success_count, failure_count
                    FROM strategy_hints
                    WHERE (task_category = ? OR task_category = 'general')
                      AND success_count >= failure_count
                    ORDER BY (success_count - failure_count) DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (safe_cat, limit),
                ).fetchall()
            finally:
                conn.close()
        if not rows:
            return ""
        return " | ".join(str(r["hint_text"]) for r in rows)

    def refresh_strategies_from_traces(self) -> Dict[str, Any]:
        """Distill TraceStore tool reliability & failure stats into reusable safe strategy hints."""
        summary = trace_store.get_telemetry_summary()
        patterns = self.detect_failure_patterns()
        insights: List[str] = []

        tools = summary.get("tools") or []
        reliable_tools = [t["name"] for t in tools if int(t.get("calls") or 0) >= 2 and int(t.get("fail_count") or 0) == 0]
        flaky_tools = [t["name"] for t in tools if int(t.get("fail_count") or 0) >= 2]
        if reliable_tools:
            insights.append(f"High-reliability tools: {', '.join(reliable_tools[:5])}.")
        if flaky_tools:
            insights.append(f"Tools experiencing failures/retries: {', '.join(flaky_tools[:4])} — validate arguments carefully.")

        with self._lock:
            conn = self._connect()
            try:
                for p in patterns[:3]:
                    if p["count"] >= 2:
                        hint = f"Avoid failure pattern '{p['pattern']}' (seen {p['count']}x): {p['sample'][:90]}"
                        conn.execute(
                            """
                            INSERT INTO strategy_hints(task_category, strategy_key, hint_text, success_count, failure_count, updated_at)
                            VALUES ('optimization', ?, ?, 1, 0, ?)
                            ON CONFLICT(strategy_key) DO UPDATE SET hint_text=excluded.hint_text, updated_at=excluded.updated_at
                            """,
                            (f"pattern::{p['pattern']}", hint, _utc_iso()),
                        )
                conn.commit()
            finally:
                conn.close()

        return {
            "scorecard": self.get_model_scorecard(),
            "failure_patterns": patterns,
            "insights": insights,
        }

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                fb_rows = conn.execute(
                    "SELECT id, trace_id, provider, model, rating, comment, created_at FROM user_feedback ORDER BY id DESC LIMIT 12"
                ).fetchall()
                st_rows = conn.execute(
                    "SELECT task_category, strategy_key, hint_text, success_count, failure_count, avg_latency_ms FROM strategy_hints ORDER BY updated_at DESC LIMIT 15"
                ).fetchall()
                ev_stats = conn.execute(
                    "SELECT COUNT(*) AS count, COALESCE(AVG(quality_score), 0.0) AS avg_score FROM eval_scores"
                ).fetchone()
            finally:
                conn.close()
        return {
            "model_scorecard": self.get_model_scorecard(),
            "failure_patterns": self.detect_failure_patterns(),
            "strategies": [dict(r) for r in st_rows],
            "recent_feedback": [dict(r) for r in fb_rows],
            "evaluations": {
                "count": int(ev_stats["count"] if ev_stats else 0),
                "avg_quality_score": round(float(ev_stats["avg_score"] if ev_stats else 0.0), 1),
            },
        }


adaptive_learning = AdaptiveLearningEngine()
