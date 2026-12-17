"""
JARVIS Local File & Folder Search Service
Hardened filesystem indexing strictly restricted to approved Windows user directories,
filtering symlinks/reparse points, path traversal payloads, and deduplicating overlapping roots.
"""

import os
import re
import time
import logging
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional

logger = logging.getLogger("jarvis.file_search")

from ..config import settings

# Raw user roots (deduplicated dynamically at runtime to eliminate double-traversal)
RAW_USER_ROOTS = [
    settings.WORKSPACE_DIR,
    Path.home() / "OneDrive" / "Desktop",
    Path.home() / "Desktop",
    Path.home() / "Documents",
    Path.home() / "Downloads",
    Path.home() / "Pictures",
    Path.home() / "Videos",
    Path.home() / "Music",
    Path.home() / "OneDrive" / "Documents",
    Path.home() / "OneDrive" / "Downloads",
    *settings.EXTRA_ALLOWED_DIRS,
]

MAX_DEPTH = 5
MAX_RESULTS = 10
INDEX_TTL_SEC = 45.0
MAX_INDEX_ENTRIES = 8000

SKIP_DIRS = {
    "__pycache__", ".git", "node_modules", "venv", ".venv",
    ".cache", "cache", "temp", "tmp", "appdata", "$recycle.bin",
    "system volume information", "programdata",
}
SKIP_EXTENSIONS = {".tmp", ".log", ".pyc", ".pyo", ".bak", ".swp", ".lock"}
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def _build_deduped_roots() -> List[Path]:
    """Resolve user directories cleanly and drop roots already nested inside another root."""
    resolved: List[Path] = []
    for raw in RAW_USER_ROOTS:
        try:
            r = raw.resolve()
            if r.exists() and r.is_dir() and r not in resolved:
                resolved.append(r)
        except Exception:
            continue

    # Sort shortest-path-first so parent roots filter out nested child roots during indexing
    resolved.sort(key=lambda p: len(p.parts))
    deduped: List[Path] = []
    for cand in resolved:
        if any(cand.is_relative_to(parent) for parent in deduped):
            continue
        deduped.append(cand)
    return deduped


def _is_reparse_or_symlink(path: Path) -> bool:
    """Detect POSIX symlinks and Windows NTFS junctions/reparse points (allowing OneDrive cloud placeholders)."""
    from ..security.file_policy import is_symlink_or_junction
    return is_symlink_or_junction(path)


def _score_match(name_l: str, query_lower: str) -> int:
    """
    Returns a relevance score for how well the filename matches the query.
    Higher = better match.
    """
    stem_l = Path(name_l).stem.lower()
    if stem_l == query_lower or name_l == query_lower:
        return 100
    if stem_l.startswith(query_lower):
        return 85
    if name_l.startswith(query_lower):
        return 80
    words = query_lower.split()
    name_words = re.split(r"[\s_\-\.]+", stem_l)
    if all(qw in name_words for qw in words):
        return 70
    if len(words) == 1:
        if query_lower in stem_l:
            coverage = len(query_lower) / max(len(stem_l), 1)
            if coverage >= 0.5:
                return 60
            if len(query_lower) <= 3:
                return 0
            return 20
    else:
        matched_words = sum(1 for qw in words if qw in name_l)
        if matched_words == len(words):
            return 55
        if matched_words >= len(words) * 0.7:
            return 35
    return 0


class FileSearchService:

    def __init__(self):
        self._lock = threading.RLock()
        self._index: List[Dict[str, Any]] = []
        self._index_built_at: float = 0.0
        self._roots_cache: Optional[List[Path]] = None

    def _get_roots(self) -> List[Path]:
        with self._lock:
            if self._roots_cache is None:
                self._roots_cache = _build_deduped_roots()
            return self._roots_cache

    @staticmethod
    def _sanitize_query(raw: str) -> Optional[str]:
        """Rejects directory traversal syntax, UNC prefixes, drive prefixes, and null bytes."""
        q = (raw or "").strip()
        if not q or "\x00" in q:
            return None
        if ".." in q or q.startswith(("\\\\", "//")) or "/" in q or "\\" in q or ":" in q:
            return None
        return q

    def is_safe_user_path(self, candidate: Path | str) -> bool:
        """Strictly verifies that target exists within an approved user root without traversal/symlink/ADS/sensitive escapes."""
        from ..security.file_policy import validate_workspace_path
        ok, _, _ = validate_workspace_path(candidate, allowed_roots=self._get_roots(), must_exist=False)
        return ok

    def _refresh_index_if_needed(self, force: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if not force and self._index and (now - self._index_built_at < INDEX_TTL_SEC):
                return self._index

            entries: List[Dict[str, Any]] = []
            seen_paths = set()

            def _walk(root: Path, depth: int):
                if depth > MAX_DEPTH or len(entries) >= MAX_INDEX_ENTRIES:
                    return
                try:
                    for entry in root.iterdir():
                        if len(entries) >= MAX_INDEX_ENTRIES:
                            break
                        try:
                            if entry.name.startswith(".") or entry.name.startswith("$"):
                                continue
                            if _is_reparse_or_symlink(entry):
                                continue
                            from ..security.file_policy import is_sensitive_file
                            if is_sensitive_file(entry):
                                continue
                            is_dir = entry.is_dir()
                            is_file = entry.is_file()
                            if entry.name.lower() in SKIP_DIRS:
                                continue
                            if is_file and entry.suffix.lower() in SKIP_EXTENSIONS:
                                continue

                            resolved_str = str(entry.resolve())
                            if resolved_str in seen_paths:
                                continue
                            seen_paths.add(resolved_str)

                            size_mb = round(entry.stat().st_size / (1024 * 1024), 2) if is_file else 0
                            entries.append({
                                "path": resolved_str,
                                "name": entry.name,
                                "name_l": entry.name.lower(),
                                "type": "folder" if is_dir else "file",
                                "size_mb": size_mb,
                            })

                            if is_dir and depth < MAX_DEPTH:
                                _walk(entry, depth + 1)
                        except (PermissionError, OSError):
                            continue
                except (PermissionError, OSError):
                    pass

            for root in self._get_roots():
                if root.exists() and not _is_reparse_or_symlink(root):
                    _walk(root, 0)

            self._index = entries
            self._index_built_at = time.time()
            logger.debug(f"[FILE_SEARCH] Indexed {len(entries)} entries across {len(self._get_roots())} user roots.")
            return self._index

    def _search(self, name_query: str, search_type: str = "both") -> List[Dict[str, Any]]:
        """
        Searches indexed approved user directories for files/folders matching sanitized name_query.
        """
        sanitized = self._sanitize_query(name_query)
        if not sanitized:
            return []
        query_lower = sanitized.lower()

        index = self._refresh_index_if_needed()
        scored: List[Dict[str, Any]] = []
        for item in index:
            if search_type != "both" and item["type"] != search_type:
                continue
            score = _score_match(item["name_l"], query_lower)
            if score > 0:
                scored.append({
                    "path": item["path"],
                    "name": item["name"],
                    "type": item["type"],
                    "size_mb": item["size_mb"],
                    "score": score,
                })

        scored.sort(key=lambda r: (-r["score"], len(r["name"])))
        return scored[:MAX_RESULTS]

    def find(self, query: str, search_type: str = "both") -> Dict[str, Any]:
        """Find files/folders matching query strictly inside approved user roots."""
        if not (query or "").strip():
            return {
                "success": False,
                "speech_response": "Please tell me the file or folder name to search for, sir."
            }

        sanitized = self._sanitize_query(query)
        if not sanitized:
            return {
                "success": False,
                "results": [],
                "speech_response": "Invalid path or directory traversal query rejected for security, sir."
            }

        results = self._search(sanitized, search_type)
        if not results:
            return {
                "success": False,
                "results": [],
                "speech_response": f"I could not find any file or folder named '{sanitized}' in your user folders, sir."
            }

        lines = []
        for i, r in enumerate(results[:5]):
            size_info = f" ({r['size_mb']} MB)" if r["type"] == "file" and r["size_mb"] > 0 else ""
            lines.append(f"{i+1}. {r['type'].title()}: {r['name']}{size_info} — {r['path']}")

        speech = f"Sir, I found {len(results)} result(s) for '{sanitized}': " + ". ".join(lines[:3]) + "."
        return {
            "success": True,
            "results": results,
            "speech_response": speech,
        }

    def open_path(self, path_str: str) -> Dict[str, Any]:
        """Opens a file or folder strictly verified to reside inside approved user directories and cleared by SecurityGateway."""
        from ..security.file_policy import validate_workspace_path
        from ..security.gateway import security_gateway

        raw = (path_str or "").strip()
        ok_p, p_reason, resolved_direct = validate_workspace_path(raw, allowed_roots=self._get_roots(), must_exist=False)

        target: Optional[Path] = None
        if ok_p and resolved_direct and resolved_direct.exists():
            target = resolved_direct
        elif raw and not Path(raw).is_absolute() and not any(tok in raw for tok in ("..", ":", "\\", "/")):
            results = self._search(raw)
            if results:
                cand = Path(results[0]["path"])
                if cand.exists() and self.is_safe_user_path(cand):
                    target = cand.resolve()

        if target is None:
            if raw and not ok_p and (":" in raw or ".." in raw or Path(raw).is_absolute()):
                return {
                    "success": False,
                    "blocked": True,
                    "speech_response": p_reason if "Blocked" in p_reason else "That path is outside your approved user directories, sir."
                }
            return {
                "success": False,
                "speech_response": f"I could not find '{path_str}' in your user folders, sir."
            }

        def _do_open():
            os.startfile(str(target))
            kind = "folder" if target.is_dir() else "file"
            try:
                from .window_manager import window_manager
                window_manager.record_opened(kind=kind, name=target.name, path=str(target))
            except Exception:
                pass
            return {
                "success": True,
                "path": str(target),
                "name": target.name,
                "speech_response": f"Opening the {kind} '{target.name}', sir."
            }

        return security_gateway.execute_guarded(
            "file_open",
            {"path": str(target)},
            _do_open,
            source="file_search_service",
        )

    def find_and_open(self, query: str) -> Dict[str, Any]:
        """Find the best-match file/folder and open it immediately."""
        res = self.find(query)
        if not res.get("success") or not res.get("results"):
            return res
        best = res["results"][0]
        open_res = self.open_path(best["path"])
        return {
            **res,
            **open_res,
            "speech_response": open_res.get("speech_response", res["speech_response"]),
        }


file_search_service = FileSearchService()
