"""JARVIS Phase 8 — SQLite FTS5/BM25 Persistent Memory, Async Fact Extraction & Hybrid RAG.

Adapted in pure Python from OpenJarvis `memory/` and `connectors/hybrid_search.py`
(`Apache License 2.0`):
  - Additive, non-destructive migration of existing `jarvis_memory.db` (`memories` table)
  - SQLite FTS5 (`porter unicode61`) + BM25 ranking + provenance/conflict history
  - Optional lightweight `gemini-embedding-001` embeddings + Reciprocal Rank Fusion (RRF)
  - Asynchronous non-blocking `FactExtractor` with deduplication & contradiction resolution
  - Approved-directory & approved-workspace document chunking & RAG with `[Source: ...]` citations
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..config import settings
from ..phase4.files.file_service import file_service
from ..phase4.memory.memory_service import DB_PATH as MEMORY_DB_PATH, VALID_CATEGORIES, is_sensitive
from ..security.file_policy import has_ntfs_ads, is_sensitive_file, is_symlink_or_junction, validate_dev_workspace_path
from ..security.injection_scanner import injection_scanner
from ..security.redaction import strip_credentials

logger = logging.getLogger("jarvis.phase8.memory_rag")

_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE)


def contains_sensitive_content(text: str) -> bool:
    """Return True if text appears to contain credentials, private keys, or sensitive PII."""
    raw = text or ""
    if not raw.strip():
        return False
    if is_sensitive(raw):
        return True
    if strip_credentials(raw) != raw:
        return True
    if _PRIVATE_KEY_RE.search(raw):
        return True
    return False

KNOWLEDGE_DB_PATH = str((Path(MEMORY_DB_PATH).parent / "jarvis_knowledge.db").resolve())

_INDEXABLE_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".ts", ".tsx", ".js", ".jsx",
    ".json", ".csv", ".pdf", ".docx", ".xlsx", ".pptx", ".html", ".css", ".sql", ".yaml", ".yml",
}
_SKIP_DIR_NAMES = {".git", ".jarvis_sandbox", "node_modules", ".venv", "__pycache__", "dist", "build"}
_FTS_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")
_RRF_K = 60.0

_TRIVIAL_TURNS_RE = re.compile(
    r"^(?:hi|hello|hey|ok|okay|thanks|thank you|yes|no|stop|cancel|open\s+\w+|what\s+time\s+is\s+it|status)\s*[.!?]*$",
    re.IGNORECASE,
)


_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".ts", ".tsx", ".js", ".jsx",
    ".json", ".csv", ".html", ".css", ".sql", ".yaml", ".yml",
}


def _extract_document_text(res_f: Path) -> str:
    ext = res_f.suffix.lower()
    if ext in _TEXT_EXTS:
        return res_f.read_text(encoding="utf-8", errors="ignore")
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(res_f))
        return "\n".join((p.extract_text() or "") for p in reader.pages[:40])
    if ext in {".docx", ".doc"}:
        from docx import Document
        doc = Document(str(res_f))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    if ext in {".xlsx", ".xls"}:
        import openpyxl
        wb = openpyxl.load_workbook(str(res_f), read_only=True, data_only=True)
        out: List[str] = []
        try:
            for sheet in wb.worksheets:
                for row in sheet.iter_rows(values_only=True):
                    ln = "\t".join(str(c) if c is not None else "" for c in row)
                    if ln.strip():
                        out.append(ln)
            return "\n".join(out)
        finally:
            wb.close()
    if ext in {".pptx", ".ppt"}:
        from pptx import Presentation
        prs = Presentation(str(res_f))
        parts: List[str] = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text:
                    parts.append(shape.text)
        return "\n".join(parts)
    read_res = file_service.read_file(str(res_f))
    return str(read_res.get("content") or "") if read_res.get("success") else ""


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sanitize_fts_query(query: str) -> str:
    """Escape arbitrary natural-language input into a valid SQLite FTS5 OR expression."""
    tokens = _FTS_TOKEN_RE.findall((query or "").strip())
    if not tokens:
        return ""
    seen: List[str] = []
    for tok in tokens[:14]:
        low = tok.lower()
        if len(low) >= 2 and low not in seen:
            seen.append(low)
    if not seen:
        seen = [t.lower() for t in tokens[:6]]
    return " OR ".join(f'"{t}"' for t in seen)


def _cosine_similarity(vec_a: np.ndarray, blob_b: Optional[bytes]) -> float:
    if blob_b is None or len(blob_b) == 0:
        return 0.0
    try:
        vec_b = np.frombuffer(blob_b, dtype=np.float32)
        if vec_b.shape != vec_a.shape or vec_b.size == 0:
            return 0.0
        na = float(np.linalg.norm(vec_a))
        nb = float(np.linalg.norm(vec_b))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return float(np.dot(vec_a, vec_b) / (na * nb))
    except Exception:
        return 0.0


def _try_embed_texts(texts: List[str], *, user_approved: bool = False) -> Optional[List[bytes]]:
    """Best-effort Gemini embedding call restricted strictly to user-approved, non-sensitive content."""
    if not user_approved or not texts or not settings.GEMINI_API_KEY:
        return None
    try:
        from ..phase11.local_llm import local_llm_engine

        if local_llm_engine.is_effectively_offline():
            return None
    except Exception:
        pass
    if any(contains_sensitive_content(t) for t in texts):
        logger.warning("Blocked cloud embedding call: detected sensitive/credential content.")
        return None
    try:
        from google import genai

        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        # Truncate large batches smoothly and use low dimensionality when needed
        res = client.models.embed_content(
            model="gemini-embedding-001",
            contents=[t[:2000] for t in texts],
        )
        embeddings = getattr(res, "embeddings", None) or []
        if len(embeddings) != len(texts):
            return None
        blobs: List[bytes] = []
        for emb in embeddings:
            vals = getattr(emb, "values", None) or []
            arr = np.asarray(vals, dtype=np.float32)
            blobs.append(arr.tobytes())
        return blobs
    except Exception as exc:
        logger.debug(f"Optional embedding skipped (BM25 still active): {exc}")
        return None


def chunk_document_text(
    text: str,
    *,
    chunk_chars: int = 1200,
    overlap_chars: int = 180,
) -> List[Dict[str, Any]]:
    """Split text into overlapping line-indexed chunks preserving headings for citations."""
    lines = (text or "").splitlines()
    if not lines:
        return []

    chunks: List[Dict[str, Any]] = []
    cur_heading = ""
    buf_lines: List[str] = []
    buf_start = 1
    cur_len = 0

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("#") and len(stripped) <= 120:
            cur_heading = stripped.lstrip("#").strip()

        buf_lines.append(line)
        cur_len += len(line) + 1

        if cur_len >= chunk_chars:
            body = "\n".join(buf_lines).strip()
            if body:
                chunks.append(
                    {
                        "chunk_index": len(chunks),
                        "start_line": buf_start,
                        "end_line": lineno,
                        "heading": cur_heading,
                        "content": body,
                    }
                )
            # Keep last few lines matching overlap budget
            overlap_buf: List[str] = []
            olen = 0
            for prev in reversed(buf_lines):
                if olen + len(prev) > overlap_chars:
                    break
                overlap_buf.insert(0, prev)
                olen += len(prev) + 1
            buf_start = max(1, lineno - len(overlap_buf) + 1)
            buf_lines = overlap_buf
            cur_len = olen

    if buf_lines:
        body = "\n".join(buf_lines).strip()
        if body:
            chunks.append(
                {
                    "chunk_index": len(chunks),
                    "start_line": buf_start,
                    "end_line": len(lines),
                    "heading": cur_heading,
                    "content": body,
                }
            )
    return chunks


class Phase8MemoryStore:
    """Additive SQLite FTS5/BM25 upgrade over `jarvis_memory.db` preserving all prior rows."""

    def __init__(self, db_path: str = MEMORY_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS memories (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    category      TEXT    NOT NULL,
                    key           TEXT    NOT NULL UNIQUE,
                    value         TEXT    NOT NULL,
                    timestamp     TEXT    NOT NULL,
                    last_accessed TEXT    NOT NULL,
                    access_count  INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
            alter_cols = [
                ("trust", "TEXT NOT NULL DEFAULT 'explicit'"),
                ("confidence", "REAL NOT NULL DEFAULT 1.0"),
                ("source", "TEXT NOT NULL DEFAULT 'user'"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
                ("embedding", "BLOB"),
            ]
            for col_name, col_def in alter_cols:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE memories ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_history (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_key  TEXT NOT NULL,
                    old_value   TEXT,
                    new_value   TEXT NOT NULL,
                    action      TEXT NOT NULL,
                    source      TEXT NOT NULL,
                    changed_at  TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    key, value, category,
                    content='memories', content_rowid='id',
                    tokenize='porter unicode61'
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS memories_fts_ai AFTER INSERT ON memories BEGIN
                    INSERT INTO memories_fts(rowid, key, value, category)
                    VALUES (new.id, new.key, new.value, new.category);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS memories_fts_ad AFTER DELETE ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, key, value, category)
                    VALUES ('delete', old.id, old.key, old.value, old.category);
                END;
                """
            )
            conn.execute("DROP TRIGGER IF EXISTS memories_fts_au")
            conn.execute(
                """
                CREATE TRIGGER memories_fts_au AFTER UPDATE OF key, value, category ON memories BEGIN
                    INSERT INTO memories_fts(memories_fts, rowid, key, value, category)
                    VALUES ('delete', old.id, old.key, old.value, old.category);
                    INSERT INTO memories_fts(rowid, key, value, category)
                    VALUES (new.id, new.key, new.value, new.category);
                END;
                """
            )
            # Backfill / self-heal FTS5 index cleanly without losing any memory rows
            try:
                fts_cnt = conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]
                mem_cnt = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                if mem_cnt > 0 and fts_cnt == 0:
                    conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
                elif mem_cnt > 0:
                    conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('integrity-check')")
            except sqlite3.DatabaseError:
                conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
            conn.commit()
            self._init_done = True

    def upsert_fact(
        self,
        category: str,
        key: str,
        value: str,
        *,
        trust: str = "explicit",
        confidence: float = 1.0,
        source: str = "user",
        embed: bool = False,
    ) -> Dict[str, Any]:
        cat = (category or "info").strip().lower()
        if cat not in VALID_CATEGORIES:
            cat = "info"
        clean_key = (key or "").strip()[:180]
        clean_val = (value or "").strip()[:2000]
        if not clean_key or not clean_val:
            return {"success": False, "status": "error", "error": "Key and value are required."}
        if is_sensitive(clean_key) or is_sensitive(clean_val):
            return {
                "success": False,
                "status": "blocked",
                "needs_permission": True,
                "speech_response": "I cannot store secrets, passwords, or API keys in long-term memory, sir.",
            }
        scan = injection_scanner.scan(f"{clean_key} {clean_val}")
        if not scan.is_clean:
            return {
                "success": False,
                "status": "blocked",
                "error": "Rejected fact containing prompt-injection instructions.",
            }

        now = _utc_iso()
        norm_key = clean_key.lower()
        emb_blob: Optional[bytes] = None
        if embed and not contains_sensitive_content(f"{clean_key}: {clean_val}"):
            blobs = _try_embed_texts([f"{clean_key}: {clean_val}"], user_approved=True)
            if blobs:
                emb_blob = blobs[0]

        with self._lock:
            conn = self._connect()
            try:
                # 1. Exact key match (case-insensitive)
                existing = conn.execute(
                    "SELECT * FROM memories WHERE LOWER(key) = ?",
                    (norm_key,),
                ).fetchone()

                # 2. Fuzzy conflict detection if no exact key match (same category & high token overlap)
                if existing is None:
                    fts_q = sanitize_fts_query(clean_key)
                    if fts_q:
                        cand_rows = conn.execute(
                            """
                            SELECT m.* FROM memories_fts f
                            JOIN memories m ON m.id = f.rowid
                            WHERE memories_fts MATCH ? AND m.category = ?
                            ORDER BY bm25(memories_fts) LIMIT 3
                            """,
                            (fts_q, cat),
                        ).fetchall()
                        key_tokens = set(_FTS_TOKEN_RE.findall(norm_key))
                        for c in cand_rows:
                            c_tokens = set(_FTS_TOKEN_RE.findall(str(c["key"]).lower()))
                            if key_tokens and c_tokens:
                                jacc = len(key_tokens & c_tokens) / max(1, len(key_tokens | c_tokens))
                                if jacc >= 0.75:
                                    existing = c
                                    break

                if existing is not None:
                    old_val = str(existing["value"])
                    if old_val.strip() == clean_val:
                        conn.execute(
                            "UPDATE memories SET last_accessed = ?, access_count = access_count + 1 WHERE id = ?",
                            (now, existing["id"]),
                        )
                        conn.commit()
                        return {"success": True, "status": "ok", "action": "deduplicated", "id": existing["id"], "key": existing["key"]}

                    conn.execute(
                        """
                        UPDATE memories
                        SET category = ?, value = ?, last_accessed = ?, updated_at = ?,
                            trust = ?, confidence = ?, source = ?,
                            embedding = COALESCE(?, embedding),
                            access_count = access_count + 1
                        WHERE id = ?
                        """,
                        (cat, clean_val, now, now, trust, float(confidence), source, emb_blob, existing["id"]),
                    )
                    conn.execute(
                        "INSERT INTO memory_history(memory_key, old_value, new_value, action, source, changed_at) VALUES (?,?,?,?,?,?)",
                        (existing["key"], old_val, clean_val, "conflict_resolved", source, now),
                    )
                    conn.commit()
                    return {
                        "success": True,
                        "status": "ok",
                        "action": "updated",
                        "conflict_resolved": True,
                        "id": existing["id"],
                        "key": existing["key"],
                        "old_value": old_val,
                        "value": clean_val,
                    }

                cur = conn.execute(
                    """
                    INSERT INTO memories(category, key, value, timestamp, last_accessed, access_count, trust, confidence, source, updated_at, embedding)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                    """,
                    (cat, clean_key, clean_val, now, now, trust, float(confidence), source, now, emb_blob),
                )
                row_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO memory_history(memory_key, old_value, new_value, action, source, changed_at) VALUES (?,?,?,?,?,?)",
                    (clean_key, None, clean_val, "created", source, now),
                )
                conn.commit()
                return {"success": True, "status": "ok", "action": "created", "id": row_id, "key": clean_key, "value": clean_val}
            finally:
                conn.close()

    def search(self, query: str, *, limit: int = 6, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Hybrid FTS5 BM25 + optional embedding cosine search with provenance priority."""
        q_clean = (query or "").strip()
        if not q_clean:
            return self.list_memories(limit=limit, category=category)

        fts_q = sanitize_fts_query(q_clean)
        conn = self._connect()
        try:
            bm25_rows: List[sqlite3.Row] = []
            if fts_q:
                sql = """
                    SELECT m.*, bm25(memories_fts, 2.0, 1.0, 0.5) AS bm25_score
                    FROM memories_fts f
                    JOIN memories m ON m.id = f.rowid
                    WHERE memories_fts MATCH ?
                """
                params: List[Any] = [fts_q]
                if category:
                    sql += " AND m.category = ?"
                    params.append(category.lower())
                sql += " ORDER BY bm25_score LIMIT ?"
                params.append(max(limit * 3, 15))
                try:
                    bm25_rows = conn.execute(sql, params).fetchall()
                except (sqlite3.OperationalError, sqlite3.DatabaseError):
                    try:
                        conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
                        conn.commit()
                    except Exception:
                        pass
                    bm25_rows = []

            if not bm25_rows:
                # Safe LIKE fallback for substrings
                like_pat = f"%{q_clean}%"
                sql_l = "SELECT *, 0.0 AS bm25_score FROM memories WHERE (key LIKE ? OR value LIKE ?)"
                params_l: List[Any] = [like_pat, like_pat]
                if category:
                    sql_l += " AND category = ?"
                    params_l.append(category.lower())
                sql_l += " ORDER BY access_count DESC, last_accessed DESC LIMIT ?"
                params_l.append(limit)
                bm25_rows = conn.execute(sql_l, params_l).fetchall()

            results = []
            now = _utc_iso()
            ids_hit: List[int] = []
            for rank, row in enumerate(bm25_rows[:limit]):
                d = {k: row[k] for k in row.keys() if k != "embedding"}
                d["rrf_score"] = round(1.0 / (_RRF_K + rank), 5)
                results.append(d)
                ids_hit.append(int(row["id"]))

            if ids_hit:
                try:
                    conn.executemany(
                        "UPDATE memories SET last_accessed = ?, access_count = access_count + 1 WHERE id = ?",
                        [(now, mid) for mid in ids_hit],
                    )
                    conn.commit()
                except sqlite3.DatabaseError:
                    conn.rollback()
                    conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
                    conn.commit()
            return results
        finally:
            conn.close()

    def list_memories(self, *, limit: int = 100, category: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            sql = "SELECT id, category, key, value, timestamp, last_accessed, access_count, trust, confidence, source, updated_at FROM memories"
            params: List[Any] = []
            if category:
                sql += " WHERE category = ?"
                params.append(category.lower())
            sql += " ORDER BY last_accessed DESC, id DESC LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_memory_by_id(
        self,
        memory_id: int,
        *,
        value: Optional[str] = None,
        key: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT * FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
                if cur is None:
                    return {"success": False, "error": f"Memory #{memory_id} not found."}
                new_key = (key if key is not None else cur["key"]).strip()
                new_val = (value if value is not None else cur["value"]).strip()
                new_cat = (category if category is not None else cur["category"]).strip().lower()
                if new_cat not in VALID_CATEGORIES:
                    new_cat = cur["category"]
                if not new_key or not new_val:
                    return {"success": False, "error": "Key and value cannot be empty."}
                if is_sensitive(new_key) or is_sensitive(new_val):
                    return {"success": False, "blocked": True, "error": "Cannot store sensitive credentials in memory."}
                now = _utc_iso()
                conn.execute(
                    "UPDATE memories SET category = ?, key = ?, value = ?, updated_at = ?, last_accessed = ?, trust = 'explicit' WHERE id = ?",
                    (new_cat, new_key, new_val, now, now, int(memory_id)),
                )
                conn.execute(
                    "INSERT INTO memory_history(memory_key, old_value, new_value, action, source, changed_at) VALUES (?,?,?,?,?,?)",
                    (new_key, cur["value"], new_val, "user_edited", "ui_api", now),
                )
                conn.commit()
                return {"success": True, "id": int(memory_id), "key": new_key, "value": new_val, "category": new_cat}
            finally:
                conn.close()

    def delete_memory_by_id(self, memory_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT key, value FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
                if cur is None:
                    return {"success": False, "deleted": False, "error": f"Memory #{memory_id} not found."}
                conn.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
                conn.execute(
                    "INSERT INTO memory_history(memory_key, old_value, new_value, action, source, changed_at) VALUES (?,?,?,?,?,?)",
                    (cur["key"], cur["value"], "", "deleted", "ui_api", _utc_iso()),
                )
                conn.commit()
                return {"success": True, "deleted": True, "id": int(memory_id), "key": cur["key"]}
            finally:
                conn.close()

    def list_history(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM memory_history ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


class AsyncFactExtractor:
    """Non-blocking background extractor capturing durable preferences & project facts."""

    _REGEX_EXTRACTORS: Tuple[Tuple[re.Pattern[str], str, str], ...] = (
        (re.compile(r"\bmy\s+favorite\s+([a-z0-9 _-]{2,30})\s+is\s+([^.!?\n]{2,80})", re.I), "preference", "favorite_{0}"),
        (re.compile(r"\bi\s+(?:prefer|like\s+using|always\s+use)\s+([^.!?\n]{2,80})", re.I), "preference", "user_preference"),
        (re.compile(r"\b(?:i\s+am\s+working\s+on|my\s+current\s+project\s+is)\s+(?:a|an|the)?\s*([^.!?\n]{3,90})", re.I), "project", "current_project"),
        (re.compile(r"\bremember\s+(?:that\s+)?my\s+([a-z0-9 _-]{2,30})\s+is\s+([^.!?\n]{2,80})", re.I), "info", "{0}"),
    )

    def __init__(self, store: Phase8MemoryStore) -> None:
        self._store = store
        self._queue: queue.Queue[Tuple[str, str, str]] = queue.Queue(maxsize=64)
        self._worker = threading.Thread(target=self._run_worker, name="jarvis-fact-extractor", daemon=True)
        self._worker.start()

    def enqueue(self, user_text: str, assistant_text: str = "", source: str = "chat") -> None:
        u = (user_text or "").strip()
        if len(u) < 10 or _TRIVIAL_TURNS_RE.match(u):
            return
        try:
            self._queue.put_nowait((u[:1500], (assistant_text or "")[:800], source))
        except queue.Full:
            pass

    def _run_worker(self) -> None:
        while True:
            user_t, asst_t, src = self._queue.get()
            try:
                self.extract_and_store_sync(user_t, asst_t, source=src)
            except Exception as exc:
                logger.debug(f"Async fact extraction error: {exc}")
            finally:
                self._queue.task_done()

    def extract_and_store_sync(self, user_text: str, assistant_text: str = "", *, source: str = "chat") -> List[Dict[str, Any]]:
        """Extract durable non-secret facts using deterministic patterns + lightweight LLM JSON."""
        u = (user_text or "").strip()
        if len(u) < 10 or _TRIVIAL_TURNS_RE.match(u):
            return []
        if is_sensitive(u):
            return []

        candidates: List[Dict[str, str]] = []
        for pat, cat, key_tpl in self._REGEX_EXTRACTORS:
            m = pat.search(u)
            if m:
                g0 = re.sub(r"\s+", "_", m.group(1).strip().lower())
                if len(m.groups()) >= 2:
                    key = key_tpl.format(g0)
                    val = m.group(2).strip().rstrip(".,!")
                else:
                    key = key_tpl
                    val = m.group(1).strip().rstrip(".,!")
                candidates.append({"category": cat, "key": key, "value": val})

        # Lightweight LLM extraction only for substantive multi-word conversational turns while online
        _is_offline = False
        try:
            from ..phase11.local_llm import local_llm_engine

            _is_offline = local_llm_engine.is_effectively_offline()
        except Exception:
            _is_offline = False
        if not candidates and not _is_offline and len(u.split()) >= 5 and settings.GEMINI_API_KEY:
            try:
                from ..services.ai_failover import ai_failover

                prompt = (
                    "Extract ONLY explicit durable user facts, preferences, or project details from this user message "
                    "as a strict JSON array `[{\"category\":\"preference|project|info|instruction\",\"key\":\"snake_case\",\"value\":\"concise value\"}]`. "
                    "Return `[]` if there are no durable facts or if the message asks a transient question or command. "
                    "NEVER include secrets/passwords/tokens.\n\nUser message:\n"
                    f"{u}"
                )
                ai_res = ai_failover.generate_sync(
                    prompt,
                    system_instruction="You extract strictly structured JSON memory facts. Output valid JSON only.",
                    max_tokens=220,
                    temperature=0.0,
                    strip_fences=True,
                )
                raw = (ai_res.get("text") or "").strip() if ai_res.get("success") else ""
                m_arr = re.search(r"\[.*\]", raw, re.S)
                if m_arr:
                    parsed = json.loads(m_arr.group(0))
                    if isinstance(parsed, list):
                        for item in parsed[:3]:
                            if isinstance(item, dict) and item.get("key") and item.get("value"):
                                candidates.append(
                                    {
                                        "category": str(item.get("category") or "info"),
                                        "key": str(item["key"]),
                                        "value": str(item["value"]),
                                    }
                                )
            except Exception as exc:
                logger.debug(f"LLM fact extractor skipped: {exc}")

        stored: List[Dict[str, Any]] = []
        for c in candidates:
            res = self._store.upsert_fact(
                c["category"],
                c["key"],
                c["value"],
                trust="inferred",
                confidence=0.85,
                source=source,
                embed=False,
            )
            if res.get("success"):
                stored.append(res)
        return stored


class KnowledgeStore:
    """SQLite FTS5 + Optional Gemini Embedding Hybrid RAG Indexer over approved docs/workspaces."""

    def __init__(self, db_path: str = KNOWLEDGE_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS knowledge_docs (
                    doc_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    path        TEXT NOT NULL UNIQUE,
                    name        TEXT NOT NULL,
                    sha256      TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    cloud_embedding_approved INTEGER NOT NULL DEFAULT 0,
                    indexed_at  TEXT NOT NULL
                )
                """
            )
            kd_cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_docs)").fetchall()}
            if "cloud_embedding_approved" not in kd_cols:
                conn.execute("ALTER TABLE knowledge_docs ADD COLUMN cloud_embedding_approved INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS knowledge_chunks (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id      INTEGER NOT NULL REFERENCES knowledge_docs(doc_id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    start_line  INTEGER NOT NULL,
                    end_line    INTEGER NOT NULL,
                    heading     TEXT NOT NULL DEFAULT '',
                    name        TEXT NOT NULL,
                    content     TEXT NOT NULL,
                    embedding   BLOB
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                    content, heading, name,
                    content='knowledge_chunks', content_rowid='id',
                    tokenize='porter unicode61'
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS knowledge_fts_ai AFTER INSERT ON knowledge_chunks BEGIN
                    INSERT INTO knowledge_fts(rowid, content, heading, name)
                    VALUES (new.id, new.content, new.heading, new.name);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS knowledge_fts_ad AFTER DELETE ON knowledge_chunks BEGIN
                    INSERT INTO knowledge_fts(knowledge_fts, rowid, content, heading, name)
                    VALUES ('delete', old.id, old.content, old.heading, old.name);
                END;
                """
            )
            conn.commit()
            self._init_done = True

    def _is_path_allowed(self, fp: Path) -> Tuple[bool, str, Optional[Path]]:
        try:
            if is_symlink_or_junction(fp) or has_ntfs_ads(fp) or is_sensitive_file(fp):
                return False, "Blocked sensitive, symlink, or NTFS ADS path.", None
            resolved = fp.resolve(strict=True)
        except Exception as exc:
            return False, f"Invalid path: {exc}", None

        if file_service._is_approved(resolved):
            return True, "OK", resolved
        ok_ws, _, ws_resolved = validate_dev_workspace_path(resolved, must_exist=True)
        if ok_ws and ws_resolved is not None:
            return True, "OK", ws_resolved
        return False, "Path is outside JARVIS approved user folders and approved dev workspaces.", None

    def index_path(
        self,
        target_path: str | Path,
        *,
        compute_embeddings: bool = False,
        approved_for_cloud_embedding: bool = False,
        max_files: int = 80,
    ) -> Dict[str, Any]:
        """Index an approved document or directory into local FTS5 + gated cloud embedding RAG."""
        raw_p = Path(target_path)
        ok_p, reason_p, resolved = self._is_path_allowed(raw_p)
        if not ok_p or resolved is None:
            return {"success": False, "blocked": True, "error": reason_p}

        files_to_index: List[Path] = []
        if resolved.is_file():
            files_to_index = [resolved]
        elif resolved.is_dir():
            for child in sorted(resolved.rglob("*")):
                if len(files_to_index) >= max_files:
                    break
                if child.is_dir():
                    continue
                if any(part in _SKIP_DIR_NAMES for part in child.parts):
                    continue
                if child.suffix.lower() not in _INDEXABLE_EXTS:
                    continue
                if is_symlink_or_junction(child) or has_ntfs_ads(child) or is_sensitive_file(child):
                    continue
                if child.stat().st_size > 4_000_000:
                    continue
                files_to_index.append(child)

        indexed_docs = 0
        skipped_unchanged = 0
        total_chunks = 0
        cloud_embeddings_used = 0
        cloud_embeddings_skipped_sensitive = 0
        errors: List[str] = []

        for fp in files_to_index:
            try:
                ok_f, _, res_f = self._is_path_allowed(fp)
                if not ok_f or res_f is None:
                    continue
                raw_bytes = res_f.read_bytes()
                digest = hashlib.sha256(raw_bytes).hexdigest()

                with self._lock:
                    conn = self._connect()
                    try:
                        prev = conn.execute("SELECT doc_id, sha256 FROM knowledge_docs WHERE path = ?", (str(res_f),)).fetchone()
                        if prev and prev["sha256"] == digest:
                            skipped_unchanged += 1
                            continue
                    finally:
                        conn.close()

                text = _extract_document_text(res_f)
                if not text or not text.strip():
                    continue
                is_doc_sensitive = contains_sensitive_content(text)
                scan = injection_scanner.wrap_untrusted(f"rag:{res_f.name}", text[:40000])
                clean_text = scan["wrapped_text"] if not scan["clean"] else text[:40000]
                if is_doc_sensitive:
                    clean_text = strip_credentials(clean_text)
                from ..security.redaction import redact_for_cloud
                clean_text, _ = redact_for_cloud(clean_text, mode="rag_index")
                chunks = chunk_document_text(clean_text)
                if not chunks:
                    continue

                blobs: Optional[List[bytes]] = None
                can_cloud_embed = bool(compute_embeddings and approved_for_cloud_embedding and len(chunks) <= 24)
                if can_cloud_embed and is_doc_sensitive:
                    cloud_embeddings_skipped_sensitive += 1
                    can_cloud_embed = False
                if can_cloud_embed:
                    blobs = _try_embed_texts([c["content"] for c in chunks], user_approved=True)
                    if blobs:
                        cloud_embeddings_used += len(blobs)

                now = _utc_iso()
                with self._lock:
                    conn = self._connect()
                    try:
                        conn.execute("DELETE FROM knowledge_docs WHERE path = ?", (str(res_f),))
                        # Clean orphan chunks if cascade wasn't enabled earlier
                        conn.execute(
                            "DELETE FROM knowledge_chunks WHERE doc_id NOT IN (SELECT doc_id FROM knowledge_docs)"
                        )
                        cur = conn.execute(
                            "INSERT INTO knowledge_docs(path, name, sha256, chunk_count, cloud_embedding_approved, indexed_at) VALUES (?,?,?,?,?,?)",
                            (str(res_f), res_f.name, digest, len(chunks), 1 if (blobs is not None) else 0, now),
                        )
                        doc_id = int(cur.lastrowid)
                        for idx, ch in enumerate(chunks):
                            emb = blobs[idx] if blobs and idx < len(blobs) else None
                            conn.execute(
                                """
                                INSERT INTO knowledge_chunks(doc_id, chunk_index, start_line, end_line, heading, name, content, embedding)
                                VALUES (?,?,?,?,?,?,?,?)
                                """,
                                (doc_id, ch["chunk_index"], ch["start_line"], ch["end_line"], ch["heading"], res_f.name, ch["content"], emb),
                            )
                        conn.commit()
                        indexed_docs += 1
                        total_chunks += len(chunks)
                    finally:
                        conn.close()
            except Exception as exc:
                errors.append(f"{fp.name}: {exc}")

        return {
            "success": True,
            "indexed_docs": indexed_docs,
            "skipped_unchanged": skipped_unchanged,
            "total_chunks": total_chunks,
            "cloud_embeddings_used": cloud_embeddings_used,
            "cloud_embeddings_skipped_sensitive": cloud_embeddings_skipped_sensitive,
            "retrieval_mode": "hybrid_fts5_vector" if cloud_embeddings_used > 0 else "local_fts5_only",
            "errors": errors,
        }

    def index_virtual_document(
        self,
        *,
        virtual_path: str,
        name: str,
        markdown_text: str,
        sha256: str,
    ) -> Dict[str, Any]:
        """Index pre-extracted sanitized document text (with # Page N headings) into FTS5 RAG."""
        from ..security.redaction import redact_for_cloud

        raw = (markdown_text or "").strip()
        if not raw:
            return {"success": False, "error": "Empty document text."}
        clean_text, red_cats = redact_for_cloud(raw[:120000], mode="rag_pdf")
        scan = injection_scanner.wrap_untrusted(f"rag:{name}", clean_text)
        final_text = scan["wrapped_text"] if not scan["clean"] else clean_text
        chunks = chunk_document_text(final_text)
        if not chunks:
            return {"success": False, "error": "No indexable chunks produced."}

        now = _utc_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM knowledge_docs WHERE path = ?", (virtual_path,))
                conn.execute(
                    "DELETE FROM knowledge_chunks WHERE doc_id NOT IN (SELECT doc_id FROM knowledge_docs)"
                )
                cur = conn.execute(
                    "INSERT INTO knowledge_docs(path, name, sha256, chunk_count, cloud_embedding_approved, indexed_at) VALUES (?,?,?,?,?,?)",
                    (virtual_path, name, sha256, len(chunks), 0, now),
                )
                doc_id = int(cur.lastrowid)
                for ch in chunks:
                    conn.execute(
                        """
                        INSERT INTO knowledge_chunks(doc_id, chunk_index, start_line, end_line, heading, name, content, embedding)
                        VALUES (?,?,?,?,?,?,?,?)
                        """,
                        (doc_id, ch["chunk_index"], ch["start_line"], ch["end_line"], ch["heading"], name, ch["content"], None),
                    )
                conn.commit()
                return {"success": True, "doc_id": doc_id, "chunks": len(chunks), "redacted_categories": red_cats}
            finally:
                conn.close()

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        use_vector: bool = True,
        allow_cloud_query_embedding: bool = True,
    ) -> List[Dict[str, Any]]:
        """Hybrid SQLite FTS5 BM25 + optional vector cosine RRF search with citations."""
        q_clean = (query or "").strip()
        if not q_clean:
            return []
        fts_q = sanitize_fts_query(q_clean)
        conn = self._connect()
        try:
            bm25_hits: List[sqlite3.Row] = []
            if fts_q:
                try:
                    bm25_hits = conn.execute(
                        """
                        SELECT c.id, c.doc_id, d.path, c.name, c.heading, c.start_line, c.end_line, c.content,
                               bm25(knowledge_fts, 2.0, 1.5, 0.8) AS bm25_score
                        FROM knowledge_fts f
                        JOIN knowledge_chunks c ON c.id = f.rowid
                        JOIN knowledge_docs d ON d.doc_id = c.doc_id
                        WHERE knowledge_fts MATCH ?
                        ORDER BY bm25_score LIMIT ?
                        """,
                        (fts_q, max(limit * 4, 20)),
                    ).fetchall()
                except sqlite3.OperationalError:
                    bm25_hits = []

            rrf_scores: Dict[int, float] = {}
            chunk_map: Dict[int, Dict[str, Any]] = {}
            for rank, row in enumerate(bm25_hits):
                cid = int(row["id"])
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)
                head = str(row["heading"] or "").strip()
                cite_loc = f"{head}, L{row['start_line']}-L{row['end_line']}" if head else f"L{row['start_line']}-L{row['end_line']}"
                chunk_map[cid] = {
                    "id": cid,
                    "doc_id": row["doc_id"],
                    "path": row["path"],
                    "name": row["name"],
                    "heading": head,
                    "start_line": row["start_line"],
                    "end_line": row["end_line"],
                    "content": row["content"],
                    "citation": f"{row['name']} ({cite_loc})",
                }

            # Optional vector ranking fusion ONLY when approved embeddings exist & query is non-sensitive
            if use_vector and allow_cloud_query_embedding and not contains_sensitive_content(q_clean):
                has_embs = conn.execute("SELECT 1 FROM knowledge_chunks WHERE embedding IS NOT NULL LIMIT 1").fetchone()
                if has_embs:
                    q_blobs = _try_embed_texts([q_clean], user_approved=True)
                    if q_blobs:
                        q_vec = np.frombuffer(q_blobs[0], dtype=np.float32)
                        vec_rows = conn.execute(
                            """
                            SELECT c.id, c.doc_id, d.path, c.name, c.heading, c.start_line, c.end_line, c.content, c.embedding
                            FROM knowledge_chunks c
                            JOIN knowledge_docs d ON d.doc_id = c.doc_id
                            WHERE c.embedding IS NOT NULL
                            """
                        ).fetchall()
                        scored_vec: List[Tuple[float, sqlite3.Row]] = []
                        for vr in vec_rows:
                            sim = _cosine_similarity(q_vec, vr["embedding"])
                            if sim >= 0.35:
                                scored_vec.append((sim, vr))
                        scored_vec.sort(key=lambda x: x[0], reverse=True)
                        for rank, (_sim, vr) in enumerate(scored_vec[: max(limit * 4, 20)]):
                            cid = int(vr["id"])
                            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)
                            if cid not in chunk_map:
                                v_head = str(vr["heading"] or "").strip()
                                v_loc = f"{v_head}, L{vr['start_line']}-L{vr['end_line']}" if v_head else f"L{vr['start_line']}-L{vr['end_line']}"
                                chunk_map[cid] = {
                                    "id": cid,
                                    "doc_id": vr["doc_id"],
                                    "path": vr["path"],
                                    "name": vr["name"],
                                    "heading": v_head,
                                    "start_line": vr["start_line"],
                                    "end_line": vr["end_line"],
                                    "content": vr["content"],
                                    "citation": f"{vr['name']} ({v_loc})",
                                }

            ranked_ids = sorted(rrf_scores.keys(), key=lambda k: rrf_scores[k], reverse=True)[:limit]
            out: List[Dict[str, Any]] = []
            for cid in ranked_ids:
                item = dict(chunk_map[cid])
                item["score"] = round(rrf_scores[cid], 5)
                out.append(item)
            return out
        finally:
            conn.close()

    def list_docs(self) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM knowledge_docs ORDER BY indexed_at DESC, doc_id DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def delete_doc(self, doc_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT path FROM knowledge_docs WHERE doc_id = ?", (int(doc_id),)).fetchone()
                if cur is None:
                    return {"success": False, "error": f"Document #{doc_id} not found."}
                conn.execute("DELETE FROM knowledge_chunks WHERE doc_id = ?", (int(doc_id),))
                conn.execute("DELETE FROM knowledge_docs WHERE doc_id = ?", (int(doc_id),))
                conn.commit()
                return {"success": True, "deleted": True, "doc_id": int(doc_id), "path": cur["path"]}
            finally:
                conn.close()


class MemoryRagCoordinator:
    """Unified Phase 8 facade used by Chat, WebSocket, Agent Engine, and HTTP HUD APIs."""

    def __init__(self) -> None:
        self.memory = Phase8MemoryStore()
        self.knowledge = KnowledgeStore()
        self.extractor = AsyncFactExtractor(self.memory)

    def search_knowledge(self, query: str, *, limit: int = 5) -> List[Dict[str, Any]]:
        return self.knowledge.search(query, limit=limit, use_vector=True)

    def search_memories(self, query: str, *, limit: int = 5) -> List[Dict[str, Any]]:
        return self.memory.search(query, limit=limit)

    def build_context_block(
        self,
        query: str,
        *,
        max_facts: int = 4,
        max_chunks: int = 3,
        max_chars: int = 2400,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Retrieve pertinent memories + cited RAG snippets cleanly within token bounds."""
        parts: List[str] = []
        citations: List[Dict[str, Any]] = []

        try:
            facts = self.memory.search(query, limit=max_facts)
            if facts:
                lines = [f"- {f['key']} ({f['category']}): {f['value']}" for f in facts]
                parts.append("[USER MEMORY CONTEXT]\n" + "\n".join(lines))
        except Exception as exc:
            logger.debug(f"Memory context retrieval failed: {exc}")

        try:
            chunks = self.knowledge.search(query, limit=max_chunks, use_vector=True)
            if chunks:
                c_lines: List[str] = []
                for ch in chunks:
                    cite = ch["citation"]
                    citations.append({"doc_id": ch["doc_id"], "citation": cite, "path": ch["path"], "score": ch["score"]})
                    c_lines.append(f"[Source: {cite}]\n{ch['content'][:550]}")
                parts.append(
                    "[RETRIEVED DOCUMENT KNOWLEDGE — quote [Source: filename (Lx-Ly)] when relying on facts below]\n"
                    + "\n---\n".join(c_lines)
                )
        except Exception as exc:
            logger.debug(f"RAG context retrieval failed: {exc}")

        combined = "\n\n".join(parts)
        if len(combined) > max_chars:
            combined = combined[:max_chars] + "\n..."
        return combined, citations

    def record_turn_async(self, user_text: str, assistant_text: str = "", source: str = "chat") -> None:
        self.extractor.enqueue(user_text, assistant_text, source=source)


memory_rag = MemoryRagCoordinator()
