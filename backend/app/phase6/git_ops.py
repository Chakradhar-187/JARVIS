"""Pure-Python Git operations inside approved Phase 6 dev workspaces via Dulwich.

Because native Windows `git.exe` (MSYS2) fails inside AppContainer profiles on
parent directory stat checks, Phase 8 implements repository initialization,
status inspection, unified diff generation, commit history logging, staging, and
commits purely in-process using ``dulwich`` strictly confined by
``validate_dev_workspace_path`` (zero hooks, zero symlink escapes, zero external
repo reads).
"""

from __future__ import annotations

import difflib
import io
from pathlib import Path
from typing import Any, Dict, List, Optional

from dulwich import patch as dulwich_patch
from dulwich import porcelain
from dulwich.errors import NotGitRepository
from dulwich.repo import Repo

from ..security.file_policy import (
    has_ntfs_ads,
    is_sensitive_file,
    is_symlink_or_junction,
    validate_dev_workspace_path,
)


_IGNORE_DIRS = {".git", ".jarvis_sandbox", "node_modules", ".venv", "__pycache__"}
_AUTHOR = "JARVIS Dev Agent <jarvis@local>"


def _is_ignored_rel(rel_path: str) -> bool:
    parts = Path(rel_path.replace("\\", "/")).parts
    return any(p in _IGNORE_DIRS for p in parts)


def _decode_entry(item: Any) -> str:
    if isinstance(item, bytes):
        return item.decode("utf-8", errors="replace")
    return str(item)


def _collect_safe_files(project_root: Path, requested_paths: Optional[List[str]] = None) -> List[str]:
    """Validate and normalize workspace-relative files safe to stage with Dulwich."""
    safe_rel: List[str] = []
    if requested_paths:
        for raw in requested_paths:
            raw_p = Path(raw)
            cand = raw_p if raw_p.is_absolute() else (project_root / raw_p)
            ok, reason, resolved = validate_dev_workspace_path(cand, project_root=project_root, must_exist=True)
            if not ok or resolved is None:
                raise ValueError(f"Blocked invalid path {raw!r}: {reason}")
            if resolved.is_dir():
                for child in resolved.rglob("*"):
                    if child.is_file() and not is_symlink_or_junction(child) and not has_ntfs_ads(child):
                        rel = child.relative_to(project_root).as_posix()
                        if not _is_ignored_rel(rel) and not is_sensitive_file(child):
                            safe_rel.append(rel)
            else:
                rel = resolved.relative_to(project_root).as_posix()
                if not _is_ignored_rel(rel) and not is_sensitive_file(resolved):
                    safe_rel.append(rel)
    else:
        for child in project_root.rglob("*"):
            if child.is_dir():
                continue
            rel = child.relative_to(project_root).as_posix()
            if _is_ignored_rel(rel):
                continue
            if is_symlink_or_junction(child) or has_ntfs_ads(child) or is_sensitive_file(child):
                continue
            ok, _, _ = validate_dev_workspace_path(child, project_root=project_root, must_exist=True)
            if ok:
                safe_rel.append(rel)
    return sorted(set(safe_rel))


def run_git_operation(
    project_root: Path,
    subcommand: str,
    *,
    paths: Optional[List[str]] = None,
    message: str = "",
    limit: int = 10,
) -> Dict[str, Any]:
    """Execute a pure-Python Dulwich Git operation strictly bounded to `project_root`."""
    ok_root, reason_root, root = validate_dev_workspace_path(project_root, must_exist=True)
    if not ok_root or root is None:
        return {"success": False, "error": reason_root}

    cmd = (subcommand or "status").strip().lower()
    allowed = ("init", "status", "diff", "log", "add", "commit")
    if cmd not in allowed:
        return {"success": False, "error": f"Unsupported git subcommand '{cmd}'. Allowed: {', '.join(allowed)}."}

    try:
        if cmd == "init":
            if not (root / ".git").exists():
                repo = porcelain.init(str(root))
                repo.close()
            else:
                repo = Repo(str(root))
                repo.close()
            return {"success": True, "subcommand": "init", "engine": "dulwich", "repo": str(root)}

        if not (root / ".git").exists():
            return {"success": False, "error": "Not a git repository yet. Run `init` first."}

        if cmd == "status":
            st = porcelain.status(str(root))
            staged_add = [_decode_entry(p) for p in st.staged.get("add", []) if not _is_ignored_rel(_decode_entry(p))]
            staged_mod = [_decode_entry(p) for p in st.staged.get("modify", []) if not _is_ignored_rel(_decode_entry(p))]
            staged_del = [_decode_entry(p) for p in st.staged.get("delete", []) if not _is_ignored_rel(_decode_entry(p))]
            unstaged = [_decode_entry(p) for p in st.unstaged if not _is_ignored_rel(_decode_entry(p))]
            untracked = [_decode_entry(p) for p in st.untracked if not _is_ignored_rel(_decode_entry(p))]
            return {
                "success": True,
                "subcommand": "status",
                "engine": "dulwich",
                "staged": {"add": staged_add, "modify": staged_mod, "delete": staged_del},
                "unstaged": unstaged,
                "untracked": untracked[:100],
            }

        if cmd == "add":
            files_to_stage = _collect_safe_files(root, paths)
            if not files_to_stage:
                return {"success": True, "subcommand": "add", "engine": "dulwich", "staged_count": 0, "files": []}
            abs_files = [str(root / rel) for rel in files_to_stage]
            porcelain.add(str(root), paths=abs_files)
            return {
                "success": True,
                "subcommand": "add",
                "engine": "dulwich",
                "staged_count": len(files_to_stage),
                "files": files_to_stage[:100],
            }

        if cmd == "commit":
            commit_msg = (message or "").strip()
            if not commit_msg:
                return {"success": False, "error": "Commit message cannot be empty."}
            # Never auto-execute repository hooks; commit cleanly in pure Python via porcelain.commit
            with Repo(str(root)) as repo:
                sha = porcelain.commit(
                    repo,
                    message=commit_msg.encode("utf-8"),
                    author=_AUTHOR.encode("utf-8"),
                    committer=_AUTHOR.encode("utf-8"),
                    sign=False,
                    no_verify=True,
                )
            hex_sha = sha.decode("ascii", errors="replace") if isinstance(sha, bytes) else str(sha)
            return {
                "success": True,
                "subcommand": "commit",
                "engine": "dulwich",
                "commit_sha": hex_sha,
                "message": commit_msg,
            }

        if cmd == "diff":
            parts: List[str] = []
            buf = io.BytesIO()
            with Repo(str(root)) as repo:
                head_tree = None
                try:
                    head_id = repo.head()
                    head_commit = repo[head_id]
                    head_tree = head_commit.tree
                except KeyError:
                    head_tree = None

                index = repo.open_index()
                index_tree = index.commit(repo.object_store)
                if head_tree is None:
                    dulwich_patch.write_tree_diff(buf, repo.object_store, None, index_tree)
                else:
                    dulwich_patch.write_tree_diff(buf, repo.object_store, head_tree, index_tree)
                staged_diff = buf.getvalue().decode("utf-8", errors="replace").strip()
                if staged_diff:
                    parts.append("# Staged vs HEAD\n" + staged_diff)

                # Also compute unstaged working-tree diffs for tracked files in index
                st = porcelain.status(str(root))
                for raw_u in st.unstaged:
                    rel_u = _decode_entry(raw_u)
                    if _is_ignored_rel(rel_u):
                        continue
                    ok_p, _, p_abs = validate_dev_workspace_path(root / rel_u, project_root=root, must_exist=True)
                    if not ok_p or p_abs is None or not p_abs.is_file():
                        continue
                    try:
                        key_b = rel_u.replace("\\", "/").encode("utf-8")
                        old_txt = ""
                        if key_b in index:
                            blob = repo.object_store[index[key_b].sha]
                            old_txt = blob.data.decode("utf-8", errors="replace")
                        new_txt = p_abs.read_text(encoding="utf-8", errors="replace")
                        ud = "".join(
                            difflib.unified_diff(
                                old_txt.splitlines(keepends=True),
                                new_txt.splitlines(keepends=True),
                                fromfile=f"a/{rel_u}",
                                tofile=f"b/{rel_u}",
                            )
                        )
                        if ud:
                            parts.append(ud)
                    except Exception:
                        continue
            diff_text = "\n".join(parts).strip()
            if len(diff_text) > 12000:
                diff_text = diff_text[:12000] + "\n...[truncated]..."
            return {
                "success": True,
                "subcommand": "diff",
                "engine": "dulwich",
                "diff": diff_text,
            }

        # log
        max_n = max(1, min(int(limit or 10), 50))
        entries: List[Dict[str, Any]] = []
        with Repo(str(root)) as repo:
            try:
                head_id = repo.head()
            except KeyError:
                return {"success": True, "subcommand": "log", "engine": "dulwich", "commits": []}
            for walk_entry in repo.get_walker(include=[head_id], max_entries=max_n):
                c = walk_entry.commit
                entries.append(
                    {
                        "sha": c.id.decode("ascii", errors="replace")[:12],
                        "author": c.author.decode("utf-8", errors="replace"),
                        "timestamp": int(c.commit_time),
                        "message": c.message.decode("utf-8", errors="replace").strip(),
                    }
                )
        return {"success": True, "subcommand": "log", "engine": "dulwich", "commits": entries}

    except NotGitRepository as exc:
        return {"success": False, "error": f"Not a valid Git repository: {exc}"}
    except Exception as exc:
        return {"success": False, "error": f"Git operation failed: {exc}"}


__all__ = ["run_git_operation"]
