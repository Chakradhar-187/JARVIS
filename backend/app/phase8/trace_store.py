"""JARVIS Phase 8 — Persistent TraceStore, Telemetry & Execution Optimization Analytics.

Adapted in pure Python from OpenJarvis `traces/{store.py, analyzer.py, collector.py}`
and `telemetry/store.py` (`Apache License 2.0`):
  - Persistent SQLite + FTS5 execution traces (`jarvis_traces.db`)
  - Step-level tool execution stats, failures, retries, latency & token tracking
  - Model & provider usage accounting (Gemini + Groq failover)
  - Credential redaction via `security.redaction.strip_credentials` prior to storage
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ..security.redaction import strip_credentials

logger = logging.getLogger("jarvis.phase8.traces")

_BASE_DIR = Path(__file__).resolve().parents[2]
TRACES_DB_PATH = str((_BASE_DIR / "data" / "jarvis_traces.db").resolve())


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_str(val: Any, limit: int = 500) -> str:
    if val is None:
        return ""
    txt = str(val)
    redacted = strip_credentials(txt)
    if len(redacted) > limit:
        return redacted[:limit] + "..."
    return redacted


class TraceStore:
    """Thread-safe SQLite + FTS5 persistence for interaction & agent traces."""

    def __init__(self, db_path: str = TRACES_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id         TEXT PRIMARY KEY,
                    source           TEXT NOT NULL,
                    query            TEXT NOT NULL,
                    response_preview TEXT NOT NULL DEFAULT '',
                    model            TEXT NOT NULL DEFAULT '',
                    provider         TEXT NOT NULL DEFAULT '',
                    status           TEXT NOT NULL DEFAULT 'running',
                    latency_ms       REAL NOT NULL DEFAULT 0.0,
                    prompt_tokens    INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens     INTEGER NOT NULL DEFAULT 0,
                    step_count       INTEGER NOT NULL DEFAULT 0,
                    retries          INTEGER NOT NULL DEFAULT 0,
                    metadata_json    TEXT NOT NULL DEFAULT '{}',
                    created_at       TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trace_steps (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id        TEXT NOT NULL REFERENCES traces(trace_id) ON DELETE CASCADE,
                    step_index      INTEGER NOT NULL DEFAULT 0,
                    step_type       TEXT NOT NULL,
                    name            TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'ok',
                    latency_ms      REAL NOT NULL DEFAULT 0.0,
                    input_preview   TEXT NOT NULL DEFAULT '',
                    output_preview  TEXT NOT NULL DEFAULT '',
                    tokens_used     INTEGER NOT NULL DEFAULT 0,
                    error           TEXT NOT NULL DEFAULT '',
                    timestamp       TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trace_steps_trace ON trace_steps(trace_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trace_steps_name ON trace_steps(name)")
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS traces_fts USING fts5(
                    trace_id, source, query, response_preview, model, provider, status,
                    content='traces', content_rowid='rowid',
                    tokenize='porter unicode61'
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS traces_fts_ai AFTER INSERT ON traces BEGIN
                    INSERT INTO traces_fts(rowid, trace_id, source, query, response_preview, model, provider, status)
                    VALUES (new.rowid, new.trace_id, new.source, new.query, new.response_preview, new.model, new.provider, new.status);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS traces_fts_au AFTER UPDATE ON traces BEGIN
                    INSERT INTO traces_fts(traces_fts, rowid, trace_id, source, query, response_preview, model, provider, status)
                    VALUES ('delete', old.rowid, old.trace_id, old.source, old.query, old.response_preview, old.model, old.provider, old.status);
                    INSERT INTO traces_fts(rowid, trace_id, source, query, response_preview, model, provider, status)
                    VALUES (new.rowid, new.trace_id, new.source, new.query, new.response_preview, new.model, new.provider, new.status);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS traces_fts_ad AFTER DELETE ON traces BEGIN
                    INSERT INTO traces_fts(traces_fts, rowid, trace_id, source, query, response_preview, model, provider, status)
                    VALUES ('delete', old.rowid, old.trace_id, old.source, old.query, old.response_preview, old.model, old.provider, old.status);
                END;
                """
            )
            try:
                t_cnt = conn.execute("SELECT COUNT(*) FROM traces").fetchone()[0]
                f_cnt = conn.execute("SELECT COUNT(*) FROM traces_fts").fetchone()[0]
                if t_cnt > 0 and f_cnt == 0:
                    conn.execute("INSERT INTO traces_fts(traces_fts) VALUES('rebuild')")
            except Exception as exc:
                logger.debug("traces_fts rebuild skipped: %s", exc)
            conn.commit()
            self._init_done = True

    def start_trace(
        self,
        *,
        source: str,
        query: str,
        model: str = "",
        provider: str = "",
        trace_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        tid = trace_id or uuid.uuid4().hex[:12]
        meta_txt = strip_credentials(json.dumps(metadata or {}, default=str))[:2000]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO traces(
                        trace_id, source, query, response_preview, model, provider,
                        status, latency_ms, prompt_tokens, completion_tokens, total_tokens,
                        step_count, retries, metadata_json, created_at
                    ) VALUES (?, ?, ?, '', ?, ?, 'running', 0.0, 0, 0, 0, 0, 0, ?, ?)
                    """,
                    (tid, _safe_str(source, 40), _safe_str(query, 800), _safe_str(model, 80), _safe_str(provider, 40), meta_txt, _utc_iso()),
                )
                conn.commit()
            finally:
                conn.close()
        return tid

    def add_step(
        self,
        trace_id: str,
        *,
        step_type: str,
        name: str,
        status: str = "ok",
        latency_ms: float = 0.0,
        input_preview: Any = "",
        output_preview: Any = "",
        tokens_used: int = 0,
        error: str = "",
    ) -> None:
        if not trace_id:
            return
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT COUNT(*) FROM trace_steps WHERE trace_id = ?", (trace_id,)).fetchone()
                idx = int(row[0]) if row else 0
                conn.execute(
                    """
                    INSERT INTO trace_steps(
                        trace_id, step_index, step_type, name, status, latency_ms,
                        input_preview, output_preview, tokens_used, error, timestamp
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        trace_id,
                        idx,
                        _safe_str(step_type, 32),
                        _safe_str(name, 80),
                        _safe_str(status, 24),
                        round(float(latency_ms or 0.0), 2),
                        _safe_str(input_preview, 400),
                        _safe_str(output_preview, 400),
                        max(0, int(tokens_used or 0)),
                        _safe_str(error, 300),
                        _utc_iso(),
                    ),
                )
                conn.execute(
                    "UPDATE traces SET step_count = step_count + 1 WHERE trace_id = ?",
                    (trace_id,),
                )
                conn.commit()
            finally:
                conn.close()

    def finish_trace(
        self,
        trace_id: str,
        *,
        status: str = "completed",
        response_preview: str = "",
        model: Optional[str] = None,
        provider: Optional[str] = None,
        latency_ms: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        retries: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not trace_id:
            return
        tot = int(total_tokens or (int(prompt_tokens or 0) + int(completion_tokens or 0)))
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
                if cur is None:
                    return
                new_meta = cur["metadata_json"]
                if metadata is not None:
                    try:
                        base_m = json.loads(new_meta or "{}")
                        if isinstance(base_m, dict):
                            base_m.update(metadata)
                            new_meta = strip_credentials(json.dumps(base_m, default=str))[:2000]
                    except Exception:
                        new_meta = strip_credentials(json.dumps(metadata, default=str))[:2000]
                conn.execute(
                    """
                    UPDATE traces SET
                        status = ?,
                        response_preview = CASE WHEN ? != '' THEN ? ELSE response_preview END,
                        model = CASE WHEN ? != '' THEN ? ELSE model END,
                        provider = CASE WHEN ? != '' THEN ? ELSE provider END,
                        latency_ms = CASE WHEN ? > 0 THEN ? ELSE latency_ms END,
                        prompt_tokens = prompt_tokens + ?,
                        completion_tokens = completion_tokens + ?,
                        total_tokens = total_tokens + ?,
                        retries = retries + ?,
                        metadata_json = ?
                    WHERE trace_id = ?
                    """,
                    (
                        _safe_str(status, 24),
                        _safe_str(response_preview, 800),
                        _safe_str(response_preview, 800),
                        _safe_str(model or "", 80),
                        _safe_str(model or "", 80),
                        _safe_str(provider or "", 40),
                        _safe_str(provider or "", 40),
                        round(float(latency_ms or 0.0), 2),
                        round(float(latency_ms or 0.0), 2),
                        max(0, int(prompt_tokens or 0)),
                        max(0, int(completion_tokens or 0)),
                        max(0, tot),
                        max(0, int(retries or 0)),
                        new_meta,
                        trace_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    def record_quick_trace(
        self,
        *,
        source: str,
        query: str,
        response_preview: str,
        model: str,
        provider: str,
        status: str = "completed",
        latency_ms: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        retries: int = 0,
        steps: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Record a self-contained request/tool interaction cleanly in one call."""
        tid = self.start_trace(source=source, query=query, model=model, provider=provider)
        for st in steps or []:
            self.add_step(
                tid,
                step_type=str(st.get("step_type") or "tool"),
                name=str(st.get("name") or "unknown"),
                status=str(st.get("status") or "ok"),
                latency_ms=float(st.get("latency_ms") or 0.0),
                input_preview=st.get("input_preview", ""),
                output_preview=st.get("output_preview", ""),
                tokens_used=int(st.get("tokens_used") or 0),
                error=str(st.get("error") or ""),
            )
        self.finish_trace(
            tid,
            status=status,
            response_preview=response_preview,
            model=model,
            provider=provider,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            retries=retries,
        )
        return tid

    def list_traces(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM traces ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def search_traces(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q_toks = re.findall(r"[a-zA-Z0-9_]+", (query or "").strip())
        if not q_toks:
            return self.list_traces(limit=limit)
        fts_q = " OR ".join(f'"{t.lower()}"' for t in q_toks[:10])
        conn = self._connect()
        try:
            try:
                rows = conn.execute(
                    """
                    SELECT t.* FROM traces_fts f
                    JOIN traces t ON t.rowid = f.rowid
                    WHERE traces_fts MATCH ?
                    ORDER BY t.created_at DESC LIMIT ?
                    """,
                    (fts_q, max(1, min(int(limit), 100))),
                ).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            except sqlite3.OperationalError:
                pass
            like_p = f"%{query.strip()}%"
            rows = conn.execute(
                "SELECT * FROM traces WHERE query LIKE ? OR source LIKE ? OR response_preview LIKE ? OR model LIKE ? ORDER BY created_at DESC LIMIT ?",
                (like_p, like_p, like_p, like_p, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_trace_detail(self, trace_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            tr = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
            if tr is None:
                return None
            steps = conn.execute(
                "SELECT * FROM trace_steps WHERE trace_id = ? ORDER BY step_index ASC",
                (trace_id,),
            ).fetchall()
            out = dict(tr)
            out["steps"] = [dict(s) for s in steps]
            return out
        finally:
            conn.close()

    def reconcile_traces(
        self,
        *,
        stale_after_sec: float = 180.0,
        active_trace_ids: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Reconcile orphaned running traces and token total invariants safely."""
        active_ids = set(active_trace_ids or set())
        now_dt = datetime.now(timezone.utc)
        reconciled_running = 0
        reconciled_totals = 0

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM traces").fetchall()
                for row in rows:
                    tid = row["trace_id"]
                    status = str(row["status"] or "")
                    pt = int(row["prompt_tokens"] or 0)
                    ct = int(row["completion_tokens"] or 0)
                    tt = int(row["total_tokens"] or 0)
                    lat = float(row["latency_ms"] or 0.0)

                    step_agg = conn.execute(
                        """
                        SELECT
                            COALESCE(SUM(tokens_used), 0) AS step_tokens,
                            COALESCE(SUM(latency_ms), 0.0) AS step_latency,
                            MAX(CASE WHEN step_type = 'llm' THEN name ELSE '' END) AS last_model
                        FROM trace_steps WHERE trace_id = ?
                        """,
                        (tid,),
                    ).fetchone()
                    s_tok = int(step_agg["step_tokens"] or 0) if step_agg else 0
                    s_lat = float(step_agg["step_latency"] or 0.0) if step_agg else 0.0
                    s_mod = str(step_agg["last_model"] or "") if step_agg else ""

                    new_status = status
                    if status == "running" and tid not in active_ids:
                        is_stale = False
                        try:
                            c_dt = datetime.fromisoformat(str(row["created_at"]))
                            if c_dt.tzinfo is None:
                                c_dt = c_dt.replace(tzinfo=timezone.utc)
                            if (now_dt - c_dt).total_seconds() >= float(stale_after_sec):
                                is_stale = True
                        except Exception:
                            is_stale = True
                        if is_stale:
                            new_status = "interrupted"
                            reconciled_running += 1

                    eff_tt = max(tt, pt + ct, s_tok)
                    eff_lat = lat if lat > 0 else round(s_lat, 2)
                    eff_mod = str(row["model"] or "") or s_mod
                    eff_prov = str(row["provider"] or "") or ("gemini" if "gemini" in eff_mod.lower() else ("groq" if eff_mod else ""))

                    if new_status != status or eff_tt != tt or eff_lat != lat or eff_mod != str(row["model"] or ""):
                        if eff_tt != tt:
                            reconciled_totals += 1
                        conn.execute(
                            """
                            UPDATE traces SET
                                status = ?,
                                total_tokens = ?,
                                latency_ms = ?,
                                model = ?,
                                provider = ?
                            WHERE trace_id = ?
                            """,
                            (new_status, eff_tt, eff_lat, eff_mod, eff_prov, tid),
                        )
                conn.commit()

                totals = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_traces,
                        SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_traces,
                        SUM(CASE WHEN status IN ('failed', 'error') THEN 1 ELSE 0 END) AS failed_traces,
                        SUM(CASE WHEN status = 'interrupted' THEN 1 ELSE 0 END) AS interrupted_traces,
                        SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running_traces,
                        COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                        COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens
                    FROM traces
                    """
                ).fetchone()
                step_sum_row = conn.execute("SELECT COALESCE(SUM(tokens_used), 0) AS s_tok FROM trace_steps").fetchone()
                pt_all = int(totals["prompt_tokens"] or 0)
                ct_all = int(totals["completion_tokens"] or 0)
                tt_all = int(totals["total_tokens"] or 0)
                attributed = pt_all + ct_all
                return {
                    "success": True,
                    "reconciled_running": reconciled_running,
                    "reconciled_totals": reconciled_totals,
                    "total_traces": int(totals["total_traces"] or 0),
                    "completed": int(totals["completed_traces"] or 0),
                    "failed": int(totals["failed_traces"] or 0),
                    "interrupted": int(totals["interrupted_traces"] or 0),
                    "running": int(totals["running_traces"] or 0),
                    "prompt_tokens": pt_all,
                    "completion_tokens": ct_all,
                    "attributed_tokens": attributed,
                    "overhead_thinking_or_step_tokens": max(0, tt_all - attributed),
                    "total_tokens": tt_all,
                    "step_tokens_sum": int(step_sum_row["s_tok"] or 0) if step_sum_row else 0,
                }
            finally:
                conn.close()

    def get_telemetry_summary(self) -> Dict[str, Any]:
        """Compute live token, model, latency, retry, and tool execution telemetry."""
        conn = self._connect()
        try:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_traces,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_traces,
                    SUM(CASE WHEN status IN ('failed', 'error') THEN 1 ELSE 0 END) AS failed_traces,
                    SUM(CASE WHEN status = 'interrupted' THEN 1 ELSE 0 END) AS interrupted_traces,
                    COALESCE(SUM(prompt_tokens), 0) AS total_prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS total_completion_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(retries), 0) AS total_retries,
                    COALESCE(AVG(NULLIF(latency_ms, 0)), 0.0) AS avg_latency_ms
                FROM traces
                """
            ).fetchone()

            by_model = conn.execute(
                """
                SELECT
                    COALESCE(NULLIF(model, ''), provider, 'unknown') AS model_name,
                    provider,
                    COUNT(*) AS calls,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(AVG(NULLIF(latency_ms, 0)), 0.0) AS avg_latency_ms
                FROM traces
                GROUP BY model_name, provider
                ORDER BY total_tokens DESC, calls DESC
                LIMIT 12
                """
            ).fetchall()

            by_tool = conn.execute(
                """
                SELECT
                    name,
                    step_type,
                    COUNT(*) AS calls,
                    SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS ok_count,
                    SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS fail_count,
                    COALESCE(AVG(NULLIF(latency_ms, 0)), 0.0) AS avg_latency_ms
                FROM trace_steps
                GROUP BY name, step_type
                ORDER BY calls DESC
                LIMIT 20
                """
            ).fetchall()

            recent = conn.execute(
                "SELECT trace_id, source, query, model, provider, status, total_tokens, latency_ms, step_count, retries, created_at FROM traces ORDER BY created_at DESC LIMIT 12"
            ).fetchall()

            total_traces = int(agg["total_traces"] or 0)
            failed_traces = int(agg["failed_traces"] or 0)
            error_rate = round((failed_traces / total_traces), 4) if total_traces else 0.0
            pt_all = int(agg["total_prompt_tokens"] or 0)
            ct_all = int(agg["total_completion_tokens"] or 0)
            tt_all = int(agg["total_tokens"] or 0)

            return {
                "totals": {
                    "traces": total_traces,
                    "completed": int(agg["completed_traces"] or 0),
                    "failed": failed_traces,
                    "interrupted": int(agg["interrupted_traces"] or 0),
                    "error_rate": error_rate,
                    "prompt_tokens": pt_all,
                    "completion_tokens": ct_all,
                    "attributed_tokens": pt_all + ct_all,
                    "overhead_tokens": max(0, tt_all - (pt_all + ct_all)),
                    "total_tokens": tt_all,
                    "retries": int(agg["total_retries"] or 0),
                    "avg_latency_ms": round(float(agg["avg_latency_ms"] or 0.0), 1),
                },
                "models": [dict(r) for r in by_model],
                "tools": [dict(r) for r in by_tool],
                "recent_traces": [dict(r) for r in recent],
                "optimization": {
                    "context_compaction": "enabled (keep_recent=6, old tool payloads stripped, thought_signature preserved)",
                    "rag_chunk_cap": "enabled (max 3 chunks <= 550 chars + top 4 facts)",
                },
            }
        finally:
            conn.close()


trace_store = TraceStore()
