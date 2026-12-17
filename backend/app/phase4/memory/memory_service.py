"""
JARVIS Phase 4 — Long-Term Memory Service
SQLite-backed persistent memory for JARVIS.
"""

import sqlite3
import os
import re
from datetime import datetime
from typing import Optional

# ---------------------------------------------------------------------------
# DB setup
# ---------------------------------------------------------------------------

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR = os.path.join(_BASE_DIR, "..", "..", "..", "data")
DB_PATH = os.path.abspath(os.path.join(_DATA_DIR, "jarvis_memory.db"))

VALID_CATEGORIES = {
    "preference", "app", "command", "info",
    "project", "context", "instruction",
}

_SENSITIVE_PATTERNS = re.compile(
    r"(password|passwd|api[_\-]?key|secret|token|auth|private[_\-]?key|"
    r"access[_\-]?key|credential|bearer|jwt)",
    re.IGNORECASE,
)


def _get_conn() -> sqlite3.Connection:
    """Return a connection to the memory DB, creating it if necessary."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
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
    conn.commit()
    return conn


def _row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def is_sensitive(text: str) -> bool:
    """Return True if *text* contains sensitive keywords (passwords, tokens, etc.)."""
    return bool(_SENSITIVE_PATTERNS.search(text))


def remember(category: str, key: str, value: str) -> dict:
    """
    Store or update a memory.

    Returns:
        On success:   {"status": "ok", "action": "created"|"updated", "key": key}
        On sensitive: {"needs_permission": True, "speech_response": "..."}
        On bad cat:   {"status": "error", "message": "..."}
    """
    if is_sensitive(key) or is_sensitive(value):
        return {
            "status": "blocked",
            "needs_permission": True,
            "speech_response": (
                f"I noticed that '{key}' looks like sensitive information such as a "
                "password, API key, or secret token. I'm not allowed to store that for "
                "your protection. Please don't share secrets with me."
            ),
        }

    # Phase 5: Scan against prompt injection payloads in memory writes
    try:
        from ...security.injection_scanner import injection_scanner
        inj_scan = injection_scanner.scan(f"{key} {value}")
        if not inj_scan.is_clean:
            return {
                "status": "blocked",
                "needs_permission": True,
                "speech_response": (
                    "For your security, I cannot store instructions containing prompt-injection "
                    "or override patterns in long-term memory, sir."
                ),
            }
    except Exception:
        return {"status": "blocked", "speech_response": "Memory security check failed (fail-closed), sir."}

    if category not in VALID_CATEGORIES:
        return {
            "status": "error",
            "message": (
                f"Unknown category '{category}'. "
                f"Valid categories: {sorted(VALID_CATEGORIES)}"
            ),
        }

    from ...phase8.memory_rag import memory_rag
    res = memory_rag.memory.upsert_fact(category, key, value, trust="explicit", confidence=1.0, source="user")
    action = "created" if res.get("action") == "created" else "updated"
    return {"status": "ok", "action": action, "key": res.get("key", key)}


def recall(query: str, limit: int = 5) -> list:
    """FTS5 BM25 hybrid search memories by key OR value."""
    from ...phase8.memory_rag import memory_rag
    return memory_rag.memory.search(query, limit=limit)


def recall_category(category: str) -> list:
    """Return all memories in a given category."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM memories WHERE category = ? ORDER BY last_accessed DESC",
            (category,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def forget(key: str) -> dict:
    """Delete a memory by exact or case-insensitive key (syncing FTS5 triggers)."""
    from ...phase8.memory_rag import memory_rag
    with memory_rag.memory._connect() as conn:
        cursor = conn.execute("DELETE FROM memories WHERE LOWER(key) = LOWER(?)", (key.strip(),))
        deleted = cursor.rowcount > 0
        conn.commit()
    return {"status": "ok", "deleted": deleted, "key": key}


def list_all() -> list:
    """Return every stored memory, most recently accessed first."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM memories ORDER BY last_accessed DESC"
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_summary() -> str:
    """Return a human-readable summary of all stored memories."""
    all_memories = list_all()
    if not all_memories:
        return "I have no memories stored yet."

    # Group by category
    by_cat: dict[str, list] = {}
    for m in all_memories:
        by_cat.setdefault(m["category"], []).append(m)

    lines = [f"I have {len(all_memories)} memories stored across {len(by_cat)} categories:\n"]
    for cat, items in sorted(by_cat.items()):
        lines.append(f"  [{cat.upper()}] — {len(items)} item(s):")
        for item in items[:5]:  # preview first 5 per category
            lines.append(f"    • {item['key']}: {item['value'][:80]}")
        if len(items) > 5:
            lines.append(f"    … and {len(items) - 5} more.")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Module-level singleton (import-friendly)
# ---------------------------------------------------------------------------

class _MemoryService:
    """Thin namespace wrapper so callers can do `memory_service.remember(...)`."""

    remember = staticmethod(remember)
    recall = staticmethod(recall)
    recall_category = staticmethod(recall_category)
    forget = staticmethod(forget)
    list_all = staticmethod(list_all)
    get_summary = staticmethod(get_summary)
    is_sensitive = staticmethod(is_sensitive)


memory_service = _MemoryService()
