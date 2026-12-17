"""
Windows-Hardened File Sensitivity & Workspace Containment Policy.

Adapted in pure Python from OpenJarvis `security/file_policy.py`,
licensed under the Apache License, Version 2.0, and extended with
Windows NTFS Alternate Data Stream (ADS), junction/reparse point,
UNC path, and case-insensitive root containment checks.
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Tuple, Union

from ..config import settings

DEFAULT_SENSITIVE_PATTERNS: frozenset[str] = frozenset(
    {
        ".env",
        ".env.*",
        "*.env",
        ".secret",
        "*.secrets",
        "credentials.*",
        "credentials",
        "*gmail_credentials*.json",
        "*gmail_token*.json",
        "*client_secret*.json",
        "*service_account*.json",
        "*firebase*.json",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "*.jks",
        "id_rsa",
        "id_rsa.*",
        "id_ed25519",
        "id_ed25519.*",
        "id_ecdsa",
        "id_ecdsa.*",
        "id_dsa",
        "id_dsa.*",
        "id_ecdsa_sk",
        "id_ed25519_sk",
        "*.kdbx",
        ".npmrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
        ".netrc",
        ".git-credentials",
        "shadow",
        "gshadow",
        "pass.txt",
        "password.txt",
        "passwords.txt",
        "ntuser.dat",
        "sam",
        "login data",
    }
)

_SENSITIVE_DIR_SEGMENTS: frozenset[str] = frozenset(
    {
        ".git",
        ".ssh",
        ".gnupg",
        ".aws",
        "credentials",
    }
)

# Windows reparse tags for symlinks and NTFS mount points (junctions).
# Cloud Files placeholders (OneDrive) use tag prefix 0x9000xxxx and are NOT blocked.
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def _strip_extended_drive_prefix(raw: str) -> str:
    """Return remainder after optional Windows drive letter so ADS colons are visible."""
    if raw.startswith("\\\\?\\") or raw.startswith("\\\\.\\"):
        raw = raw[4:]
        if raw.lower().startswith("unc\\"):
            return raw[4:]
    if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":":
        return raw[2:]
    return raw


def has_ntfs_ads(raw_path: Union[str, Path]) -> bool:
    """Return True if *raw_path* references an NTFS Alternate Data Stream (`file:stream`)."""
    raw = str(raw_path or "").strip()
    if not raw:
        return False
    tail = _strip_extended_drive_prefix(raw)
    return ":" in tail


def _paths_for_policy(path: Path) -> Iterator[Path]:
    """Yield original path, symlink hop targets (if any), and resolved path."""
    yield path
    candidate = path
    for _ in range(40):
        try:
            target = candidate.readlink()
        except OSError:
            break
        candidate = target if target.is_absolute() else candidate.parent / target
        yield candidate
    try:
        yield path.resolve(strict=False)
    except (OSError, RuntimeError):
        return


def _matches_sensitive_name(path_str: str) -> bool:
    p = Path(path_str)
    name = p.name.lower()
    # Win32 trailing dots/spaces and ADS suffixes must not mask credential names.
    alias = name.partition(":")[0].rstrip(" .")
    full = str(p).lower().replace("\\", "/")

    # Check path directory components (e.g. backend/credentials/ or .ssh/)
    parts = [part.lower().rstrip(" .") for part in p.parts if part]
    for seg in parts[:-1]:
        if seg in _SENSITIVE_DIR_SEGMENTS:
            return True

    for pattern in DEFAULT_SENSITIVE_PATTERNS:
        if any(fnmatch.fnmatchcase(val, pattern) for val in (name, alias, full)):
            return True
    return False


def is_sensitive_file(path: Union[str, Path]) -> bool:
    """Return True if *path* (or any symlink/ADS alias) matches a sensitive credential/secret."""
    if has_ntfs_ads(path):
        # Also test stripped name; ADS itself is always unsafe in file ops
        pass
    try:
        return any(_matches_sensitive_name(str(c)) for c in _paths_for_policy(Path(path)))
    except Exception:
        # Fail closed on inspection error
        return True


def is_symlink_or_junction(path: Path) -> bool:
    """
    Detect POSIX/Windows symlinks and NTFS junctions along *path* and its existing ancestors,
    without falsely flagging OneDrive Cloud Files folders.
    """
    try:
        cur = path
        checked = set()
        while str(cur) not in checked:
            checked.add(str(cur))
            if cur.is_symlink() or os.path.islink(cur):
                return True
            if os.name == "nt" and cur.exists():
                st = os.lstat(cur)
                attrs = getattr(st, "st_file_attributes", 0)
                if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                    tag = getattr(st, "st_reparse_tag", 0)
                    # Block junctions and symlinks explicitly; allow OneDrive cloud tags (0x9000xxxx)
                    if tag in (_IO_REPARSE_TAG_MOUNT_POINT, _IO_REPARSE_TAG_SYMLINK):
                        return True
                    if tag != 0 and (tag & 0xF0000000) != 0x90000000:
                        return True
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    except OSError:
        # Fail closed if filesystem metadata cannot be safely inspected
        return True
    return False


def get_allowed_roots() -> List[Path]:
    """Return deduplicated, resolved approved user & workspace roots."""
    raw_roots = [
        settings.WORKSPACE_DIR,
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.home() / "Pictures",
        Path.home() / "Videos",
        Path.home() / "Music",
        Path.home() / "OneDrive" / "Desktop",
        Path.home() / "OneDrive" / "Documents",
        Path.home() / "OneDrive" / "Downloads",
        *settings.EXTRA_ALLOWED_DIRS,
    ]
    roots: List[Path] = []
    seen = set()
    for root in raw_roots:
        try:
            r = root.resolve(strict=False)
            key = os.path.normcase(str(r))
            if key not in seen:
                seen.add(key)
                roots.append(r)
        except Exception:
            continue
    return roots


def _is_within_root(target: Path, root: Path) -> bool:
    t_norm = Path(os.path.normcase(str(target)))
    r_norm = Path(os.path.normcase(str(root)))
    try:
        return t_norm.is_relative_to(r_norm)
    except ValueError:
        return False


def validate_workspace_path(
    raw_path: Union[str, Path],
    *,
    allowed_roots: Optional[Iterable[Path]] = None,
    must_exist: bool = False,
) -> Tuple[bool, str, Optional[Path]]:
    """
    Validate a path before filesystem access.
    Fail-closed on: empty strings, null bytes, UNC paths, NTFS Alternate Data Streams,
    raw `..` traversal escapes, symlinks/NTFS junctions, sensitive credential patterns,
    and out-of-workspace paths.
    """
    raw = str(raw_path or "").strip()
    if not raw or "\x00" in raw:
        return False, "Blocked: empty or null-byte path.", None

    # Reject Windows UNC network shares and extended device namespaces
    if raw.startswith("\\\\") or raw.startswith("//"):
        return False, "Blocked: UNC network or device paths are not permitted.", None

    # Reject NTFS Alternate Data Streams (e.g. notes.txt:secret, file::$DATA)
    if has_ntfs_ads(raw):
        return False, "Blocked: NTFS Alternate Data Streams (:) are not permitted.", None

    p = Path(raw).expanduser()

    # Reject hidden trailing dots/spaces aliasing filenames on Win32
    stripped_name = p.name.rstrip(" .") if p.name else ""
    if p.name and p.name not in (".", "..") and p.name != stripped_name:
        if not stripped_name:
            return False, "Blocked: invalid trailing-dot filename.", None
        alias_p = p.with_name(stripped_name)
        if is_sensitive_file(alias_p):
            return False, "Blocked: sensitive file alias detected.", None

    # Reject symlinks / NTFS junctions on the path or its parent directories
    if is_symlink_or_junction(p):
        return False, "Blocked: symlinks and NTFS junctions are not permitted.", None

    if is_sensitive_file(p):
        return False, "Blocked: access to sensitive credential or key files is prohibited.", None

    try:
        resolved = p.resolve(strict=must_exist)
    except (OSError, RuntimeError) as exc:
        return False, f"Blocked: invalid or inaccessible path ({type(exc).__name__}).", None

    if is_sensitive_file(resolved):
        return False, "Blocked: resolved target matches sensitive credential pattern.", None

    # Enforce explicit Windows system blocklist regardless of roots
    res_low = str(resolved).lower().replace("\\", "/")
    for sys_dir in ("/windows/", "/programdata/microsoft/", "/system volume information"):
        if sys_dir in res_low:
            return False, "Blocked: protected operating system path.", None

    # Enforce root containment (if explicit traversal '..' used, containment still checks final resolved path,
    # and never permits escaping configured roots)
    roots = list(allowed_roots) if allowed_roots is not None else get_allowed_roots()
    norm_roots = []
    for r in roots:
        try:
            norm_roots.append(Path(r).resolve(strict=False))
        except Exception:
            continue

    if not any(_is_within_root(resolved, r) for r in norm_roots):
        return False, "Blocked: path is outside approved workspace and user directories.", None

    return True, "OK", resolved


def filter_sensitive_paths(paths: Iterable[Union[str, Path]]) -> List[Path]:
    """Return only non-sensitive paths from *paths*."""
    return [Path(p) for p in paths if not is_sensitive_file(p)]


_EXTRA_SESSION_DEV_ROOTS: List[Path] = []


def register_approved_dev_root(path: Union[str, Path]) -> Tuple[bool, str, Optional[Path]]:
    """Explicitly register a dedicated dev workspace root after safety validation."""
    raw = str(path or "").strip()
    if not raw or "\x00" in raw or raw.startswith(("\\\\", "//")) or has_ntfs_ads(raw):
        return False, "Blocked: invalid or unsafe workspace path.", None
    p = Path(raw).expanduser()
    if is_symlink_or_junction(p) or is_sensitive_file(p):
        return False, "Blocked: symlink, junction, or sensitive path cannot be a dev workspace.", None
    try:
        resolved = p.resolve(strict=False)
    except Exception as exc:
        return False, f"Blocked: cannot resolve workspace ({type(exc).__name__}).", None

    # Never register core JARVIS backend/frontend/credentials or Windows system dirs as dev workspace
    core_dirs = [
        settings.PROJECT_ROOT.resolve(strict=False) / "backend",
        settings.PROJECT_ROOT.resolve(strict=False) / "frontend",
        settings.BASE_DIR.resolve(strict=False) / "credentials",
        settings.DATA_DIR.resolve(strict=False),
    ]
    for protected in core_dirs:
        if _is_within_root(resolved, protected) or resolved == settings.PROJECT_ROOT.resolve(strict=False):
            return False, "Blocked: core JARVIS runtime directories cannot be modified by autonomous dev agent.", None
    res_low = str(resolved).lower().replace("\\", "/")
    if any(seg in res_low for seg in ("/windows/", "/program files", "/programdata/")):
        return False, "Blocked: OS system directories cannot be dev workspaces.", None

    resolved.mkdir(parents=True, exist_ok=True)
    if all(os.path.normcase(str(resolved)) != os.path.normcase(str(r)) for r in _EXTRA_SESSION_DEV_ROOTS):
        _EXTRA_SESSION_DEV_ROOTS.append(resolved)
    return True, "OK", resolved


def get_approved_dev_roots() -> List[Path]:
    """Return strictly segregated dev-workspace roots (excludes core JARVIS source & credentials)."""
    raw_roots = [
        settings.DEV_WORKSPACES_DIR,
        *settings.EXTRA_DEV_WORKSPACES,
        *_EXTRA_SESSION_DEV_ROOTS,
    ]
    roots: List[Path] = []
    seen = set()
    for root in raw_roots:
        try:
            r = root.resolve(strict=False)
            key = os.path.normcase(str(r))
            if key not in seen:
                seen.add(key)
                roots.append(r)
        except Exception:
            continue
    return roots


def validate_dev_workspace_path(
    raw_path: Union[str, Path],
    *,
    project_root: Optional[Union[str, Path]] = None,
    must_exist: bool = False,
) -> Tuple[bool, str, Optional[Path]]:
    """
    Fail-closed path validator strictly confining autonomous coding tools to approved dev workspaces.
    Protects JARVIS backend/frontend, .env/credentials, SQLite core DBs, and unrelated user folders.
    """
    dev_roots = get_approved_dev_roots()
    if project_root is not None:
        raw_pr = str(project_root).strip()
        pr_res = Path(raw_pr).expanduser().resolve(strict=False)
        if not any(_is_within_root(pr_res, r) for r in dev_roots):
            return False, "Blocked: project workspace is outside approved dev workspaces.", None
        roots_to_check = [pr_res]
    else:
        roots_to_check = dev_roots

    ok, reason, resolved = validate_workspace_path(
        raw_path, allowed_roots=roots_to_check, must_exist=must_exist
    )
    if not ok or resolved is None:
        return False, reason, None

    # Double-check exclusion of JARVIS runtime & core data files even if root overlapped
    core_protected = [
        settings.PROJECT_ROOT.resolve(strict=False) / "backend",
        settings.PROJECT_ROOT.resolve(strict=False) / "frontend",
        settings.DATA_DIR.resolve(strict=False),
    ]
    for protected in core_protected:
        if _is_within_root(resolved, protected):
            return False, "Blocked: autonomous agent cannot access core JARVIS source or data.", None

    return True, "OK", resolved


__all__ = [
    "DEFAULT_SENSITIVE_PATTERNS",
    "has_ntfs_ads",
    "is_sensitive_file",
    "is_symlink_or_junction",
    "get_allowed_roots",
    "get_approved_dev_roots",
    "register_approved_dev_root",
    "validate_workspace_path",
    "validate_dev_workspace_path",
    "filter_sensitive_paths",
]
