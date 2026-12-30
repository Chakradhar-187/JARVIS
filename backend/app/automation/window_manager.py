"""
JARVIS Universal Window Manager
Controls top-level application windows across the Windows 11 desktop:
Focus, minimize, maximize, restore, resize, close, and list windows.
Features target application verification and disambiguation.
"""

from . import desktop_init
import ctypes
import re
import time
import threading
from collections import deque
from pathlib import Path
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, asdict
import psutil

try:
    import win32gui
    import win32process
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

SW_HIDE = 0
SW_NORMAL = 1
SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9
WM_CLOSE = 0x0010

_thread_desktop = threading.local()

def ensure_default_desktop():
    """Ensures current thread is attached to the active user desktop station without leaking handles."""
    if getattr(_thread_desktop, "attached", False):
        return
    h_desk = None
    try:
        h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
        if h_desk:
            user32.SetThreadDesktop(h_desk)
            _thread_desktop.attached = True
    except Exception:
        pass
    finally:
        if h_desk:
            try:
                user32.CloseDesktop(h_desk)
            except Exception:
                pass

@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process_name: str
    pid: int
    rect: Dict[str, int]
    is_minimized: bool
    is_maximized: bool
    is_active: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

class WindowManager:
    def __init__(self):
        self._open_lock = threading.RLock()
        self._recent_opened: deque = deque(maxlen=12)

    def record_opened(
        self,
        kind: str,
        name: str,
        path: str = "",
        hwnd: int = 0,
        process_name: str = "",
    ) -> None:
        """Track the most recently opened app, file, or folder for smart follow-up closing ('close it')."""
        entry = {
            "kind": (kind or "app").lower(),
            "name": (name or "").strip(),
            "path": (path or "").strip(),
            "hwnd": int(hwnd or 0),
            "process_name": (process_name or "").strip(),
            "opened_at": time.time(),
        }
        if not entry["name"] and not entry["path"] and not entry["hwnd"]:
            return
        with self._open_lock:
            self._recent_opened.append(entry)

    def get_last_opened(self, kind_hint: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return the most recently opened app/file/folder matching optional kind hint."""
        with self._open_lock:
            if not self._recent_opened:
                return None
            if kind_hint:
                kh = kind_hint.lower()
                for item in reversed(self._recent_opened):
                    if item.get("kind") == kh:
                        return dict(item)
            return dict(self._recent_opened[-1])

    def list_windows(self, include_invisible: bool = False) -> List[WindowInfo]:
        import time as _t
        windows: List[WindowInfo] = []
        active_hwnd = user32.GetForegroundWindow()

        if not HAS_WIN32:
            return windows

        def enum_cb(hwnd, extra):
            if not include_invisible and not win32gui.IsWindowVisible(hwnd):
                return True

            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True

            if title in ["Program Manager", "Windows Input Experience"]:
                return True

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc_name = "unknown"
            try:
                p = psutil.Process(pid)
                proc_name = p.name()
            except Exception:
                pass

            try:
                rect = win32gui.GetWindowRect(hwnd)
                rect_dict = {
                    "left": rect[0], "top": rect[1], "right": rect[2], "bottom": rect[3],
                    "width": rect[2] - rect[0], "height": rect[3] - rect[1]
                }
            except Exception:
                rect_dict = {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}

            try:
                placement = win32gui.GetWindowPlacement(hwnd)
                show_cmd = placement[1]
                is_min = (show_cmd == win32con.SW_SHOWMINIMIZED)
                is_max = (show_cmd == win32con.SW_SHOWMAXIMIZED)
            except Exception:
                is_min = False
                is_max = False

            is_act = (hwnd == active_hwnd)

            windows.append(WindowInfo(
                hwnd=hwnd,
                title=title,
                process_name=proc_name,
                pid=pid,
                rect=rect_dict,
                is_minimized=is_min,
                is_maximized=is_max,
                is_active=is_act,
            ))
            return True

        # Enumerate across all worker threads cleanly:
        # Handle AnyIO/worker thread desktop isolation (winerr 5/258 or silent empty EnumWindows)
        # and UIA-locked threads (winerr 170) via EnumDesktopWindows fallback.
        for attempt in range(3):
            windows.clear()
            try:
                win32gui.EnumWindows(enum_cb, windows)
                if not windows and attempt == 0:
                    ensure_default_desktop()
                    continue
                break
            except Exception as e:
                winerr = getattr(e, "winerror", None)
                if winerr in (5, 258) and attempt < 2:
                    ensure_default_desktop()
                elif winerr == 170 and attempt < 2:
                    _t.sleep(0.05)
                else:
                    # Fallback: direct EnumDesktopWindows on "Default" desktop without touching SetThreadDesktop
                    h_desk = None
                    try:
                        h_desk = user32.OpenDesktopW("Default", 0, False, 0x0041)
                        if h_desk:
                            windows.clear()
                            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                            cb_ptr = WNDENUMPROC(lambda hwnd, _l: bool(enum_cb(int(hwnd), windows)))
                            user32.EnumDesktopWindows(h_desk, cb_ptr, 0)
                            return windows
                    except Exception:
                        pass
                    finally:
                        if h_desk:
                            try:
                                user32.CloseDesktop(h_desk)
                            except Exception:
                                pass
                    raise
        return windows

    def _score_window_match(self, w: WindowInfo, query: str) -> int:
        """Dynamic multi-signal matcher for window titles, filenames, aliases, and executable names."""
        q = (query or "").lower().strip()
        if not q:
            return 0
        q_clean = re.sub(r"^(?:the|my|this|that)\s+", "", q).strip()
        if not q_clean:
            return 0

        title_l = (w.title or "").lower()
        proc_l = (w.process_name or "").lower()
        proc_stem = proc_l[:-4] if proc_l.endswith(".exe") else proc_l
        file_stem = Path(q_clean).stem.lower() if "." in q_clean or "\\" in q_clean or "/" in q_clean else ""

        if title_l == q_clean or proc_l == q_clean or proc_stem == q_clean:
            return 100
        if q_clean in title_l or q_clean in proc_stem or q_clean in proc_l:
            return 90
        if file_stem and len(file_stem) >= 2 and (file_stem in title_l or file_stem == proc_stem):
            return 85

        # Expand aliases & installed app executable stems dynamically via app_registry
        alias_terms = set()
        if q_clean in ("file explorer", "explorer", "folders", "my files"):
            if proc_stem == "explorer" and "program manager" not in title_l:
                return 80
        try:
            from .app_registry import COMMON_ALIASES, app_registry
            for app_name, als in COMMON_ALIASES.items():
                if q_clean == app_name or q_clean in als or app_name in q_clean:
                    alias_terms.add(app_name)
                    alias_terms.update(a for a in als if len(a) >= 3)
            for app_rec in app_registry.find_app(q_clean)[:3]:
                alias_terms.add(app_rec.name.lower())
                alias_terms.update(a.lower() for a in (app_rec.aliases or []) if len(a) >= 3)
                exe_b = Path(app_rec.executable_path or "").stem.lower()
                if exe_b and "!" not in exe_b:
                    alias_terms.add(exe_b)
        except Exception:
            pass

        for term in alias_terms:
            if not term:
                continue
            if term == proc_stem or term in title_l:
                return 80
            if len(term) >= 4 and term in proc_stem:
                return 75

        q_tokens = [tok for tok in re.split(r"[\s_\-\.]+", q_clean) if len(tok) >= 2]
        if q_tokens:
            hay = f"{title_l} {proc_stem}"
            if all(tok in hay for tok in q_tokens):
                return 70
        return 0

    def find_windows(self, query: str) -> List[WindowInfo]:
        q = query.lower().strip()
        all_wins = self.list_windows()
        if not q:
            return all_wins

        scored = []
        for w in all_wins:
            sc = self._score_window_match(w, q)
            if sc > 0:
                scored.append((sc, w))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [w for _, w in scored]

    def get_active_window(self) -> Optional[WindowInfo]:
        ensure_default_desktop()
        active_hwnd = user32.GetForegroundWindow()
        if not active_hwnd:
            return None
        wins = self.list_windows()
        for w in wins:
            if w.hwnd == active_hwnd:
                return w
        return None

    def focus_window(self, query_or_hwnd: Any) -> Dict[str, Any]:
        ensure_default_desktop()
        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        try:
            # 0. Early-return if already foreground (avoids unnecessary Alt menu highlight!)
            if user32.GetForegroundWindow() == hwnd:
                active = next((w for w in self.list_windows() if w.hwnd == hwnd), None)
                return {
                    "success": True,
                    "hwnd": hwnd,
                    "verified_foreground": True,
                    "title": active.title if active else str(hwnd),
                    "message": f"Window '{active.title if active else hwnd}' is already focused and active.",
                }

            # 1. Restore window if minimized
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            user32.BringWindowToTop(hwnd)

            # 2. Only escalate to Alt-tap + AttachThreadInput when Windows blocked SetForegroundWindow
            if user32.GetForegroundWindow() != hwnd:
                user32.keybd_event(0x12, 0, 0, 0)  # ALT down
                user32.keybd_event(0x12, 0, 2, 0)  # ALT up

                cur_thread = kernel32.GetCurrentThreadId()
                fg_hwnd = user32.GetForegroundWindow()
                fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0

                if cur_thread != fg_thread and fg_thread != 0:
                    user32.AttachThreadInput(cur_thread, fg_thread, True)

                HWND_TOPMOST = -1
                HWND_NOTOPMOST = -2
                SWP_NOSIZE = 0x0001
                SWP_NOMOVE = 0x0002
                SWP_SHOWWINDOW = 0x0040
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)

                if cur_thread != fg_thread and fg_thread != 0:
                    user32.AttachThreadInput(cur_thread, fg_thread, False)

            verified_fg = (user32.GetForegroundWindow() == hwnd)
            active = next((w for w in self.list_windows() if w.hwnd == hwnd), None)
            return {
                "success": True,
                "hwnd": hwnd,
                "verified_foreground": verified_fg,
                "title": active.title if active else str(hwnd),
                "message": f"Window '{active.title if active else hwnd}' {'is now focused and active' if verified_fg else 'was restored and requested to focus'}.",
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to focus window: {str(e)}"}

    def minimize_window(self, query_or_hwnd: Any) -> Dict[str, Any]:
        ensure_default_desktop()
        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        try:
            user32.ShowWindow(hwnd, SW_MINIMIZE)
            return {"success": True, "hwnd": hwnd, "message": "Window minimized successfully."}
        except Exception as e:
            return {"success": False, "error": f"Failed to minimize window: {str(e)}"}

    def maximize_window(self, query_or_hwnd: Any) -> Dict[str, Any]:
        ensure_default_desktop()
        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        try:
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
            return {"success": True, "hwnd": hwnd, "message": "Window maximized successfully."}
        except Exception as e:
            return {"success": False, "error": f"Failed to maximize window: {str(e)}"}

    def restore_window(self, query_or_hwnd: Any) -> Dict[str, Any]:
        ensure_default_desktop()
        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        try:
            user32.ShowWindow(hwnd, SW_RESTORE)
            return {"success": True, "hwnd": hwnd, "message": "Window restored successfully."}
        except Exception as e:
            return {"success": False, "error": f"Failed to restore window: {str(e)}"}

    def resize_and_position(self, query_or_hwnd: Any, x: int, y: int, width: int, height: int) -> Dict[str, Any]:
        ensure_default_desktop()
        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        try:
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.MoveWindow(hwnd, x, y, width, height, True)
            return {
                "success": True,
                "hwnd": hwnd,
                "rect": {"x": x, "y": y, "width": width, "height": height},
                "message": f"Window resized and moved to ({x}, {y}, {width}x{height})."
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to reposition window: {str(e)}"}

    _PROTECTED_PROCS = {
        "antigravity.exe", "explorer.exe", "dwm.exe", "csrss.exe",
        "winlogon.exe", "lsass.exe", "svchost.exe", "services.exe",
        "system", "idle", "python.exe", "pythonw.exe", "conhost.exe",
    }

    @staticmethod
    def _is_window_gone(hwnd: int) -> bool:
        try:
            return not bool(user32.IsWindow(hwnd)) or not bool(win32gui.IsWindowVisible(hwnd))
        except Exception:
            return True

    def close_target(self, target_query: str, force: bool = False) -> Dict[str, Any]:
        """
        Intelligently closes ANY opened application, window, browser file tab, or file/folder
        using recent-opened tracking ('close it'/'close the file'), dynamic window matching,
        process command-line inspection, and verified WM_CLOSE / process cleanup.
        """
        ensure_default_desktop()
        raw_q = (target_query or "").strip()
        ql = raw_q.lower()
        recent_entry = None

        # 1. Resolve pronouns & generic nouns ("it", "this", "that", "the file", "the app")
        pronoun_map = {
            "it": None, "this": None, "that": None, "last": None,
            "last one": None, "last opened": None,
            "the file": "file", "that file": "file", "this file": "file", "file": "file",
            "the folder": "folder", "that folder": "folder", "folder": "folder",
            "the app": "app", "that app": "app", "this app": "app", "app": "app",
            "the application": "app", "that application": "app", "the window": None,
        }
        if ql in pronoun_map:
            recent_entry = self.get_last_opened(pronoun_map[ql]) or self.get_last_opened()
            if not recent_entry:
                return {
                    "success": False,
                    "error": "No recently opened app or file is tracked to close.",
                    "message": "No recently opened application or file found to close, sir.",
                }
            # Direct HWND try first if recorded
            rec_hwnd = int(recent_entry.get("hwnd") or 0)
            if rec_hwnd and user32.IsWindow(rec_hwnd) and win32gui.IsWindowVisible(rec_hwnd):
                raw_q = str(rec_hwnd)
            else:
                raw_q = recent_entry.get("name") or recent_entry.get("path") or raw_q
            ql = raw_q.lower()

        if raw_q.isdigit():
            tgt_hwnd = int(raw_q)
            res = self.close_window(tgt_hwnd, force=force)
            if res.get("success"):
                gone = False
                for _ in range(10):
                    time.sleep(0.15)
                    if self._is_window_gone(tgt_hwnd):
                        gone = True
                        break
                label = recent_entry.get("name") if recent_entry else raw_q
                res["closed_name"] = label
                if gone:
                    res["message"] = f"Closed {label}, sir."
                else:
                    res["pending_prompt"] = True
                    res["message"] = f"Sent close command to {label}. It may be waiting on a confirmation dialog, sir."
            return res

        # Determine if target looks like a specific opened file (vs browser itself)
        is_explicit_browser = any(b in ql for b in ("chrome", "google chrome", "edge", "microsoft edge", "brave", "firefox", "browser"))
        looks_like_file = bool(
            (recent_entry and recent_entry.get("kind") in ("file", "folder"))
            or re.search(r"\.[a-z0-9]{1,5}$", ql)
        )
        file_stem = Path(ql).stem.lower()

        # 2. Search ALL visible top-level windows dynamically
        matches = self.find_windows(raw_q)
        if not matches and recent_entry and recent_entry.get("process_name"):
            matches = self.find_windows(recent_entry["process_name"])

        if matches:
            w = matches[0]
            proc_l = (w.process_name or "").lower()

            # Protect JARVIS/IDE host unless explicitly named
            if proc_l == "antigravity.exe" and "antigravity" not in ql:
                matches = [m for m in matches if m.process_name.lower() != "antigravity.exe"]
                w = matches[0] if matches else None

            if w:
                # Smart tab close when an opened file (.pdf, .png, .html) was opened inside Chrome/Edge
                if not is_explicit_browser and looks_like_file and proc_l in ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe"):
                    orig_title = w.title
                    self.focus_window(w.hwnd)
                    time.sleep(0.22)
                    import pyautogui as _w_pag
                    _w_pag.hotkey("ctrl", "w")
                    time.sleep(0.55)
                    cur_wins = {cw.hwnd: cw.title for cw in self.list_windows()}
                    if w.hwnd not in cur_wins or cur_wins.get(w.hwnd) != orig_title:
                        label = recent_entry.get("name") if recent_entry else raw_q
                        return {
                            "success": True,
                            "hwnd": w.hwnd,
                            "closed_name": label,
                            "message": f"Closed {label}, sir.",
                        }

                # Standard standalone window / Explorer folder close via WM_CLOSE + verification
                res = self.close_window(w.hwnd, force=force)
                if res.get("success"):
                    gone = False
                    for _ in range(10):
                        time.sleep(0.15)
                        if self._is_window_gone(w.hwnd):
                            gone = True
                            break
                    # If WM_CLOSE didn't exit cleanly and force requested (or non-protected app hung)
                    if not gone and force and proc_l not in self._PROTECTED_PROCS:
                        try:
                            psutil.Process(w.pid).terminate()
                            time.sleep(0.3)
                            gone = self._is_window_gone(w.hwnd)
                        except Exception:
                            pass
                    if not gone:
                        return {
                            "success": True,
                            "hwnd": w.hwnd,
                            "closed_name": w.title,
                            "pending_prompt": True,
                            "message": f"Sent close command to '{w.title}'. It may be waiting on an unsaved confirmation dialog, sir.",
                        }
                    res["closed_name"] = recent_entry.get("name") if recent_entry else (w.title or raw_q)
                    res["message"] = f"Closed {res['closed_name']}, sir."
                    return res

        # 3. Fallback: scan running psutil processes by name / app_registry / file path in cmdline
        q_clean = re.sub(r"^(?:the|my|this|that)\s+", "", ql).strip()
        cand_names = {q_clean, file_stem}
        try:
            from .app_registry import app_registry
            for app_rec in app_registry.find_app(q_clean)[:3]:
                cand_names.add(app_rec.name.lower())
                exe_b = Path(app_rec.executable_path or "").stem.lower()
                if exe_b and "!" not in exe_b:
                    cand_names.add(exe_b)
        except Exception:
            pass
        cand_names = {c for c in cand_names if c and len(c) >= 2}
        path_hint = (recent_entry.get("path", "").lower() if recent_entry else "")

        # Build ancestor PID tree (current backend + parent shell/IDE) so cmdline heuristics never self-terminate
        import os as _wm_os
        protected_pids = {_wm_os.getpid()}
        try:
            _cur_p = psutil.Process(_wm_os.getpid())
            for _par in _cur_p.parents():
                protected_pids.add(_par.pid)
        except Exception:
            pass
        shell_procs = self._PROTECTED_PROCS | {
            "powershell.exe", "pwsh.exe", "cmd.exe", "windowsterminal.exe", "openconsole.exe"
        }

        matched_pids = []
        matched_proc_label = raw_q
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if p.info.get("pid") in protected_pids:
                    continue
                pname = (p.info.get("name") or "").lower()
                if not pname or pname in shell_procs:
                    continue
                pstem = pname[:-4] if pname.endswith(".exe") else pname
                cmd_str = " ".join(p.info.get("cmdline") or []).lower()
                if (
                    any(c == pstem or (len(c) >= 3 and c in pstem) for c in cand_names)
                    or (path_hint and path_hint in cmd_str)
                    or (file_stem and len(file_stem) >= 3 and file_stem in cmd_str)
                ):
                    matched_pids.append(p)
                    matched_proc_label = p.info.get("name") or raw_q
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if matched_pids:
            # First try WM_CLOSE on any window owned by matched PIDs (including invisible UWP frames)
            all_w = self.list_windows(include_invisible=True)
            pid_set = {p.pid for p in matched_pids}
            closed_any = False
            for mw in all_w:
                if mw.pid in pid_set:
                    user32.PostMessageW(mw.hwnd, WM_CLOSE, 0, 0)
                    closed_any = True
            if closed_any:
                time.sleep(0.5)
            # Cleanly terminate if process didn't exit from WM_CLOSE
            still_up = [p for p in matched_pids if p.is_running()]
            for p in still_up:
                try:
                    p.terminate()
                    p.wait(timeout=1.5)
                    closed_any = True
                except Exception:
                    pass
            if closed_any:
                return {
                    "success": True,
                    "closed_name": recent_entry.get("name") if recent_entry else matched_proc_label,
                    "message": f"Closed {recent_entry.get('name') if recent_entry else raw_q}, sir.",
                }

        return {
            "success": False,
            "error": f"Could not find an active window or process matching '{target_query}'.",
            "message": f"I could not find '{target_query}' open on your desktop right now, sir.",
        }

    def close_window(self, query_or_hwnd: Any, force: bool = False) -> Dict[str, Any]:
        ensure_default_desktop()
        if isinstance(query_or_hwnd, str) and not query_or_hwnd.isdigit():
            return self.close_target(query_or_hwnd, force=force)

        hwnd = self._resolve_hwnd(query_or_hwnd)
        if not hwnd:
            return {"success": False, "error": f"No window found matching '{query_or_hwnd}'"}

        target_info = None
        for w in self.list_windows(include_invisible=True):
            if w.hwnd == hwnd:
                target_info = w
                break

        title = target_info.title if target_info else str(hwnd)

        try:
            if force and target_info and target_info.pid:
                p = psutil.Process(target_info.pid)
                p.terminate()
                return {
                    "success": True,
                    "hwnd": hwnd,
                    "message": f"Force closed process '{target_info.process_name}' (PID: {target_info.pid})."
                }

            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return {
                "success": True,
                "hwnd": hwnd,
                "message": f"Dispatched close directive to window '{title}'. If unsaved changes exist, application may prompt to save."
            }
        except Exception as e:
            return {"success": False, "error": f"Failed to close window: {str(e)}"}

    def _resolve_hwnd(self, query_or_hwnd: Any) -> Optional[int]:
        if isinstance(query_or_hwnd, int):
            if user32.IsWindow(query_or_hwnd):
                return query_or_hwnd
            return None

        if isinstance(query_or_hwnd, str):
            if query_or_hwnd.isdigit():
                h = int(query_or_hwnd)
                return h if user32.IsWindow(h) else None

            matches = self.find_windows(query_or_hwnd)
            if matches:
                return matches[0].hwnd
        return None

window_manager = WindowManager()
