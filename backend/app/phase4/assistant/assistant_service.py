"""
JARVIS Personal Assistant Service v4.0
Manages reminders, tasks, and notes using SQLite.
All data persists across restarts.
"""

import sqlite3
import time
import logging
import threading
from pathlib import Path
from typing import Optional, List, Dict, Any

logger = logging.getLogger("jarvis.assistant")

DATA_DIR = Path(__file__).resolve().parent.parent.parent.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
ASSISTANT_DB = DATA_DIR / "jarvis_assistant.db"


class AssistantService:
    def __init__(self):
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(ASSISTANT_DB), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _init_db(self):
        conn = self._get_conn()
        conn.execute("""CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            due_timestamp REAL,
            due_text TEXT DEFAULT '',
            recurring TEXT DEFAULT 'none',
            done INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            notified INTEGER DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            category TEXT DEFAULT 'general',
            priority TEXT DEFAULT 'normal',
            due_text TEXT DEFAULT '',
            due_timestamp REAL,
            done INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            completed_at REAL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )""")
        conn.commit()

    def create_reminder(self, title: str, due_text: str = "", due_timestamp: float = None,
                        description: str = "", recurring: str = "none") -> Dict[str, Any]:
        if due_timestamp is None and (due_text or "").strip():
            try:
                from ...phase9.scheduler import parse_natural_schedule
                parsed = parse_natural_schedule(due_text.strip())
                due_timestamp = float(parsed["next_run_at"])
                if recurring == "none" and parsed["schedule_kind"] != "once":
                    recurring = f"{parsed['schedule_kind']}:{parsed['schedule_expr']}"
            except Exception:
                pass
        with self._lock:
            now = time.time()
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO reminders (title, description, due_timestamp, due_text, recurring, created_at) VALUES (?,?,?,?,?,?)",
                (title, description, due_timestamp, due_text, recurring, now)
            )
            conn.commit()
            due_info = f" at {due_text}" if due_text else ""
            return {"success": True, "reminder_id": cur.lastrowid, "speech_response": f"Reminder set{due_info}: '{title}', sir."}

    def list_reminders(self, include_done: bool = False) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            q = "SELECT * FROM reminders" + ("" if include_done else " WHERE done=0") + " ORDER BY created_at ASC"
            rows = [dict(r) for r in conn.execute(q).fetchall()]
            if not rows:
                return {"success": True, "reminders": [], "speech_response": "No pending reminders, sir."}
            items = "; ".join(f"{r['title']}{' ('+r['due_text']+')' if r['due_text'] else ''}" for r in rows[:5])
            return {"success": True, "reminders": rows, "speech_response": f"{len(rows)} reminder(s): {items}"}

    def delete_reminder(self, reminder_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
            conn.commit()
            return {"success": True, "speech_response": "Reminder deleted, sir."}

    def get_due_reminders(self) -> List[Dict[str, Any]]:
        with self._lock:
            now = time.time()
            conn = self._get_conn()
            due: List[Dict[str, Any]] = []
            try:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE done=0 AND notified=0 AND due_timestamp IS NOT NULL AND due_timestamp<=?",
                    (now,),
                ).fetchall()
                for row in rows:
                    cur = conn.execute(
                        "UPDATE reminders SET notified=1 WHERE id=? AND notified=0",
                        (row["id"],),
                    )
                    if cur.rowcount == 1:
                        item = dict(row)
                        item["notified"] = 1
                        due.append(item)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            return due

    def create_task(self, title: str, description: str = "", category: str = "general",
                    priority: str = "normal", due_text: str = "") -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO tasks (title, description, category, priority, due_text, created_at) VALUES (?,?,?,?,?,?)",
                (title, description, category, priority, due_text, time.time())
            )
            conn.commit()
            return {"success": True, "task_id": cur.lastrowid, "speech_response": f"Task created: '{title}', sir."}

    def list_tasks(self, include_done: bool = False, category: str = None) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            q = "SELECT * FROM tasks WHERE 1=1"
            params = []
            if not include_done:
                q += " AND done=0"
            if category:
                q += " AND category=?"
                params.append(category)
            q += " ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, created_at ASC"
            rows = [dict(r) for r in conn.execute(q, params).fetchall()]
            if not rows:
                return {"success": True, "tasks": [], "speech_response": "No pending tasks, sir."}
            items = "; ".join(f"{t['title']} [{t['priority']}]" for t in rows[:5])
            return {"success": True, "tasks": rows, "speech_response": f"{len(rows)} task(s): {items}"}

    def complete_task(self, task_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            conn.execute("UPDATE tasks SET done=1, completed_at=? WHERE id=?", (time.time(), task_id))
            conn.commit()
            return {"success": True, "speech_response": f"Task {task_id} marked complete, sir."}

    def delete_task(self, task_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            conn.commit()
            return {"success": True, "speech_response": f"Task {task_id} deleted, sir."}

    def create_note(self, title: str, content: str, tags: str = "") -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            conn = self._get_conn()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO notes (title, content, tags, created_at, updated_at) VALUES (?,?,?,?,?)",
                (title, content, tags, now, now)
            )
            conn.commit()
            return {"success": True, "note_id": cur.lastrowid, "speech_response": f"Note '{title}' saved, sir."}

    def search_notes(self, query: str) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            q = f"%{query.lower()}%"
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM notes WHERE lower(title) LIKE ? OR lower(content) LIKE ? ORDER BY updated_at DESC",
                (q, q)
            ).fetchall()]
            if not rows:
                return {"success": True, "notes": [], "speech_response": f"No notes found for '{query}', sir."}
            return {"success": True, "notes": rows, "speech_response": f"Found {len(rows)} note(s), sir."}

    def list_notes(self) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            rows = [dict(r) for r in conn.execute("SELECT * FROM notes ORDER BY updated_at DESC").fetchall()]
            if not rows:
                return {"success": True, "notes": [], "speech_response": "No notes yet, sir."}
            items = "; ".join(r["title"] for r in rows[:5])
            return {"success": True, "notes": rows, "speech_response": f"{len(rows)} note(s): {items}"}

    def delete_note(self, note_id: int) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_conn()
            conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
            conn.commit()
            return {"success": True, "speech_response": f"Note {note_id} deleted, sir."}

    def get_daily_summary(self) -> Dict[str, Any]:
        tasks = self.list_tasks()
        reminders = self.list_reminders()
        t_count = len(tasks.get("tasks", []))
        r_count = len(reminders.get("reminders", []))
        speech = f"You have {t_count} pending task(s) and {r_count} upcoming reminder(s), sir."
        return {"success": True, "tasks": tasks.get("tasks",[]), "reminders": reminders.get("reminders",[]), "speech_response": speech}


    def close(self) -> None:
        with self._lock:
            try:
                if self._conn is not None:
                    self._conn.close()
                    self._conn = None
            except Exception:
                pass


import atexit as _atexit

assistant_service = AssistantService()
_atexit.register(assistant_service.close)
