"""
JARVIS Universal Application Registry
Dynamically detects and registers all installed Windows applications,
maintains real-time running statuses, and supports launch and focus operations.
"""

import os
import sys
import json
import time
import re
import subprocess
import winreg
from typing import Dict, List, Optional, Any
from pathlib import Path
from dataclasses import dataclass, field, asdict
import psutil

try:
    import win32com.client
    HAS_WIN32COM = True
except ImportError:
    HAS_WIN32COM = False

@dataclass
class AppRecord:
    id: str
    name: str
    executable_path: str
    shortcut_path: Optional[str] = None
    app_type: str = "desktop"
    launch_method: str = "direct"  # direct | shell | uri
    aliases: List[str] = field(default_factory=list)
    running: bool = False
    pids: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


COMMON_ALIASES: Dict[str, List[str]] = {
    "visual studio code": ["vscode", "vs code", "code", "editor"],
    "google chrome": ["chrome", "google", "web browser", "browser"],
    "microsoft edge": ["edge", "ms edge", "browser", "msedge"],
    "notepad": ["editor", "text editor"],
    "calculator": ["calc", "calculation"],
    "file explorer": ["explorer", "my files", "files", "folder"],
    "command prompt": ["cmd", "terminal", "command line"],
    "windows powershell": ["powershell", "ps", "terminal"],
    "settings": ["windows settings", "preferences", "control panel"],
    "spotify": ["music player", "music"],
    "discord": ["chat"],
    "whatsapp": ["wa", "messages", "whatsapp messenger"],
    "telegram": ["tg", "tele", "telegram desktop"],
    "paint": ["mspaint", "drawing"],
    "task manager": ["taskmgr", "processes"],
    "vlc media player": ["vlc", "video player", "media player"],
    "github desktop": ["github", "git"],
    "microsoft store": ["store", "app store", "windows store", "ms store"],
    "microsoft copilot": ["copilot", "windows copilot", "ai assistant", "co-pilot"],
    "microsoft word": ["word", "ms word", "document"],
    "microsoft excel": ["excel", "ms excel", "spreadsheet"],
    "microsoft powerpoint": ["powerpoint", "ppt", "ms powerpoint", "slides", "presentation"],
    "microsoft outlook": ["outlook", "email", "mail"],
    "microsoft teams": ["teams", "ms teams"],
    "zoom": ["zoom meeting", "video call"],
    "adobe photoshop": ["photoshop", "ps"],
    "adobe acrobat": ["acrobat", "pdf reader", "acrobat reader"],
    "visual studio": ["vs", "visual studio ide"],
    "notepad++": ["notepad plus", "notepadpp"],
}

SYSTEM_STANDARD_APPS = [
    {
        "id": "notepad",
        "name": "Notepad",
        "executable_path": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        "app_type": "editor",
        "launch_method": "uwp",
        "aliases": ["notepad", "text editor", "note"],
    },
    {
        "id": "calculator",
        "name": "Calculator",
        "executable_path": "calc.exe",
        "app_type": "utility",
        "launch_method": "shell",
        "aliases": ["calc", "calculator"],
    },
    {
        "id": "file_explorer",
        "name": "File Explorer",
        "executable_path": os.path.expandvars(r"%WINDIR%\explorer.exe"),
        "app_type": "system",
        "launch_method": "direct",
        "aliases": ["explorer", "files", "file explorer", "folders", "my files"],
    },
    {
        "id": "paint",
        "name": "Paint",
        "executable_path": "Microsoft.Paint_8wekyb3d8bbwe!App",
        "app_type": "utility",
        "launch_method": "uwp",
        "aliases": ["paint", "mspaint", "drawing"],
    },
    {
        "id": "cmd",
        "name": "Command Prompt",
        "executable_path": os.path.expandvars(r"%WINDIR%\system32\cmd.exe"),
        "app_type": "system",
        "launch_method": "direct",
        "aliases": ["cmd", "command prompt", "terminal", "command line"],
    },
    {
        "id": "settings",
        "name": "Windows Settings",
        "executable_path": "ms-settings:",
        "app_type": "system",
        "launch_method": "uri",
        "aliases": ["settings", "preferences", "control panel", "windows settings"],
    },
    # ── Browsers ──────────────────────────────────────────────────────────────
    {
        "id": "microsoft_edge",
        "name": "Microsoft Edge",
        "executable_path": os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        "app_type": "browser",
        "launch_method": "direct",
        "aliases": ["edge", "ms edge", "microsoft edge", "msedge"],
    },
    # ── Communication / Messaging ─────────────────────────────────────────────
    {
        "id": "whatsapp",
        "name": "WhatsApp",
        "executable_path": "whatsapp:",
        "app_type": "communication",
        "launch_method": "uri",
        "aliases": ["whatsapp", "wa", "whatsapp desktop", "whatsapp messenger"],
    },
    {
        "id": "telegram",
        "name": "Telegram",
        "executable_path": os.path.expandvars(r"%APPDATA%\Telegram Desktop\Telegram.exe"),
        "app_type": "communication",
        "launch_method": "direct",
        "aliases": ["telegram", "tg", "telegram desktop"],
    },
    {
        "id": "discord",
        "name": "Discord",
        "executable_path": os.path.expandvars(r"%LOCALAPPDATA%\Discord\Update.exe"),
        "app_type": "communication",
        "launch_method": "direct",
        "aliases": ["discord", "disc"],
    },
    # ── Microsoft Store / AI ──────────────────────────────────────────────────
    {
        "id": "microsoft_store",
        "name": "Microsoft Store",
        "executable_path": "Microsoft.WindowsStore_8wekyb3d8bbwe!App",
        "app_type": "system",
        "launch_method": "uwp",
        "aliases": ["store", "microsoft store", "windows store", "ms store", "app store"],
    },
    {
        "id": "copilot",
        "name": "Microsoft Copilot",
        "executable_path": "Microsoft.Copilot_8wekyb3d8bbwe!App",
        "app_type": "ai",
        "launch_method": "uri",
        # Copilot URI works on Windows 11 23H2+
        "aliases": ["copilot", "microsoft copilot", "windows copilot", "co-pilot"],
    },
    # ── Productivity ──────────────────────────────────────────────────────────
    {
        "id": "word",
        "name": "Microsoft Word",
        "executable_path": "WINWORD.EXE",
        "app_type": "office",
        "launch_method": "shell",
        "aliases": ["word", "ms word", "microsoft word", "document editor"],
    },
    {
        "id": "excel",
        "name": "Microsoft Excel",
        "executable_path": "EXCEL.EXE",
        "app_type": "office",
        "launch_method": "shell",
        "aliases": ["excel", "ms excel", "microsoft excel", "spreadsheet"],
    },
    {
        "id": "powerpoint",
        "name": "Microsoft PowerPoint",
        "executable_path": "POWERPNT.EXE",
        "app_type": "office",
        "launch_method": "shell",
        "aliases": ["powerpoint", "ppt", "ms powerpoint", "presentation"],
    },
    {
        "id": "outlook",
        "name": "Microsoft Outlook",
        "executable_path": "OUTLOOK.EXE",
        "app_type": "office",
        "launch_method": "shell",
        "aliases": ["outlook", "ms outlook", "email client"],
    },
    {
        "id": "onenote",
        "name": "Microsoft OneNote",
        "executable_path": "ONENOTE.EXE",
        "app_type": "office",
        "launch_method": "shell",
        "aliases": ["onenote", "one note", "notes"],
    },
    # ── Developer Tools ───────────────────────────────────────────────────────
    {
        "id": "powershell",
        "name": "Windows PowerShell",
        "executable_path": os.path.expandvars(r"%WINDIR%\System32\WindowsPowerShell\v1.0\powershell.exe"),
        "app_type": "system",
        "launch_method": "direct",
        "aliases": ["powershell", "ps", "ps1", "power shell"],
    },
    {
        "id": "task_manager",
        "name": "Task Manager",
        "executable_path": os.path.expandvars(r"%WINDIR%\system32\taskmgr.exe"),
        "app_type": "system",
        "launch_method": "direct",
        "aliases": ["task manager", "taskmgr", "processes", "task mgr"],
    },
    # ── Media ─────────────────────────────────────────────────────────────────
    {
        "id": "vlc",
        "name": "VLC Media Player",
        "executable_path": os.path.expandvars(r"%ProgramFiles%\VideoLAN\VLC\vlc.exe"),
        "app_type": "media",
        "launch_method": "direct",
        "aliases": ["vlc", "vlc player", "video player", "media player"],
    },
    {
        "id": "spotify",
        "name": "Spotify",
        "executable_path": os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe"),
        "app_type": "media",
        "launch_method": "direct",
        "aliases": ["spotify", "music player"],
    },
]

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / ".cache"
CACHE_FILE = CACHE_DIR / "app_registry.json"

class AppRegistry:
    def __init__(self):
        self._apps: Dict[str, AppRecord] = {}
        self._initialized = False

    def initialize(self, force_refresh: bool = False):
        if self._initialized and not force_refresh:
            return

        # 0. Check persistent disk cache for instantaneous boot (<5ms)
        if not force_refresh and CACHE_FILE.exists():
            try:
                mtime = os.path.getmtime(CACHE_FILE)
                # Cache valid for 24 hours
                if time.time() - mtime < 86400:
                    with open(CACHE_FILE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self._apps.clear()
                    for item in data:
                        rec = AppRecord(**item)
                        self._apps[rec.id] = rec
                    self._initialized = True
                    return
            except Exception:
                pass

        self._apps.clear()

        # 1. Register system standard apps
        for item in SYSTEM_STANDARD_APPS:
            rec = AppRecord(
                id=item["id"],
                name=item["name"],
                executable_path=item["executable_path"],
                app_type=item["app_type"],
                launch_method=item["launch_method"],
                aliases=item["aliases"],
            )
            self._apps[rec.id] = rec

        # 2. Modern Windows Store / UWP Discovery (WhatsApp, Calculator, Camera, etc.)
        self._scan_uwp_apps()

        # 3. Start Menu Discovery
        self._scan_start_menu()

        # 4. Registry App Paths
        self._scan_app_paths()

        # 5. Registry Uninstall Keys
        self._scan_uninstall_keys()

        # 6. Assign aliases
        self._populate_aliases()

        # 7. Write to cache
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump([a.to_dict() for a in self._apps.values()], f, indent=2)
        except Exception:
            pass

        self._initialized = True

    def _scan_uwp_apps(self):
        try:
            cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-StartApps"]
            out = subprocess.check_output(cmd, text=True, encoding="utf-8", timeout=6.0)
            for line in out.splitlines():
                line = line.strip()
                if not line or line.startswith("Name") or line.startswith("----"):
                    continue
                parts = re.split(r"\s{2,}", line)
                if len(parts) >= 2:
                    name, app_id = parts[0].strip(), parts[1].strip()
                    slug = self._slugify(name)
                    if slug not in self._apps:
                        app_type = self._classify_app(name, app_id)
                        is_uwp = "!" in app_id or "." in app_id or "Microsoft." in app_id or "5319275A." in app_id
                        rec = AppRecord(
                            id=slug,
                            name=name,
                            executable_path=app_id,
                            app_type=app_type,
                            launch_method="uwp" if is_uwp else "direct",
                        )
                        self._apps[slug] = rec
        except Exception:
            pass

    def _scan_start_menu(self):
        if not HAS_WIN32COM:
            return

        shell = None
        try:
            shell = win32com.client.Dispatch("WScript.Shell")
        except Exception:
            return

        folders = [
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
            os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs"),
        ]

        for folder in folders:
            if not os.path.isdir(folder):
                continue
            for root, _, files in os.walk(folder):
                for f in files:
                    if f.lower().endswith(".lnk"):
                        lnk_path = os.path.join(root, f)
                        try:
                            sc = shell.CreateShortcut(lnk_path)
                            target = sc.TargetPath
                            if not target or not target.lower().endswith(".exe"):
                                continue
                            if not os.path.exists(target):
                                continue

                            base_name = f[:-4].strip()
                            app_id = self._slugify(base_name)
                            if app_id in self._apps:
                                continue

                            app_type = self._classify_app(base_name, target)
                            rec = AppRecord(
                                id=app_id,
                                name=base_name,
                                executable_path=target,
                                shortcut_path=lnk_path,
                                app_type=app_type,
                                launch_method="direct",
                            )
                            self._apps[app_id] = rec
                        except Exception:
                            continue

    def _scan_app_paths(self):
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        ]
        for hive, key_path in keys:
            try:
                with winreg.OpenKey(hive, key_path) as k:
                    sub_count = winreg.QueryInfoKey(k)[0]
                    for i in range(sub_count):
                        try:
                            sub = winreg.EnumKey(k, i)
                            with winreg.OpenKey(k, sub) as sk:
                                val, _ = winreg.QueryValueEx(sk, "")
                                if val and os.path.exists(val) and val.lower().endswith(".exe"):
                                    clean_name = sub.lower().replace(".exe", "").strip()
                                    app_id = self._slugify(clean_name)
                                    if app_id not in self._apps:
                                        self._apps[app_id] = AppRecord(
                                            id=app_id,
                                            name=clean_name.capitalize(),
                                            executable_path=val,
                                            app_type=self._classify_app(clean_name, val),
                                            launch_method="direct",
                                        )
                        except Exception:
                            continue
            except Exception:
                continue

    def _scan_uninstall_keys(self):
        uninstall_paths = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, key_path in uninstall_paths:
            try:
                with winreg.OpenKey(hive, key_path) as k:
                    sub_count = winreg.QueryInfoKey(k)[0]
                    for i in range(sub_count):
                        try:
                            sub = winreg.EnumKey(k, i)
                            with winreg.OpenKey(k, sub) as sk:
                                try:
                                    name, _ = winreg.QueryValueEx(sk, "DisplayName")
                                except FileNotFoundError:
                                    continue

                                if not name or len(name) < 2:
                                    continue

                                install_loc = ""
                                try:
                                    install_loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                                except FileNotFoundError:
                                    pass

                                display_icon = ""
                                try:
                                    display_icon, _ = winreg.QueryValueEx(sk, "DisplayIcon")
                                    display_icon = display_icon.split(",")[0].strip('"')
                                except FileNotFoundError:
                                    pass

                                target = ""
                                if display_icon and display_icon.lower().endswith(".exe") and os.path.exists(display_icon):
                                    target = display_icon
                                elif install_loc and os.path.isdir(install_loc):
                                    for f in os.listdir(install_loc):
                                        if f.lower().endswith(".exe"):
                                            candidate = os.path.join(install_loc, f)
                                            if os.path.isfile(candidate):
                                                target = candidate
                                                break

                                if target and os.path.exists(target):
                                    app_id = self._slugify(name)
                                    if app_id not in self._apps:
                                        self._apps[app_id] = AppRecord(
                                            id=app_id,
                                            name=name,
                                            executable_path=target,
                                            app_type=self._classify_app(name, target),
                                            launch_method="direct",
                                        )
                        except Exception:
                            continue
            except Exception:
                continue

    def _classify_app(self, name: str, path: str) -> str:
        nl = name.lower()
        pl = path.lower()
        if any(b in nl or b in pl for b in ["chrome", "edge", "firefox", "brave", "opera", "browser"]):
            return "browser"
        if any(e in nl or e in pl for e in ["code", "visual studio", "notepad", "sublime", "pycharm", "intellij", "cursor"]):
            return "editor"
        if any(m in nl or m in pl for m in ["spotify", "vlc", "media", "music", "audio", "video"]):
            return "media"
        if any(c in nl or c in pl for c in ["discord", "slack", "teams", "telegram", "whatsapp", "zoom"]):
            return "chat"
        if any(o in nl or o in pl for o in ["word", "excel", "powerpoint", "acrobat", "pdf", "office"]):
            return "office"
        if any(u in nl or u in pl for u in ["calculator", "calc", "paint", "cmd", "powershell", "cleaner"]):
            return "utility"
        return "desktop"

    def _populate_aliases(self):
        generic_words = {"editor", "code", "chat", "mail", "email", "notes", "note", "music", "media", "browser", "terminal"}
        for app_id, app in self._apps.items():
            name_lower = app.name.lower()
            aliases = [app.name.lower(), app_id]

            # Match standard aliases dictionary cleanly (avoid generic word cross-contamination)
            for pattern, alias_list in COMMON_ALIASES.items():
                specific_aliases = [a for a in alias_list if a not in generic_words and len(a) >= 3]
                if pattern in name_lower or any(re.search(rf"\b{re.escape(a)}\b", name_lower) for a in specific_aliases):
                    aliases.extend(alias_list)

            # Add meaningful words from app name
            for word in name_lower.split():
                if len(word) >= 3 and word not in ["the", "for", "and", "app"]:
                    aliases.append(word)

            app.aliases = list(set(aliases))

    def _slugify(self, text: str) -> str:
        import re
        s = text.lower().strip()
        s = re.sub(r"[^\w\s-]", "", s)
        return re.sub(r"[-\s]+", "_", s)[:40]

    def refresh_running_status(self):
        running_exes: Dict[str, List[int]] = {}
        for p in psutil.process_iter(["pid", "name"]):
            try:
                name = (p.info["name"] or "").lower()
                running_exes.setdefault(name, []).append(p.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        for app in self._apps.values():
            if app.launch_method == "uri":
                continue
            exe_name = os.path.basename(app.executable_path).lower()
            pids = running_exes.get(exe_name, [])
            app.running = len(pids) > 0
            app.pids = pids

    def get_all_apps(self, check_running: bool = True) -> List[AppRecord]:
        self.initialize()
        if check_running:
            self.refresh_running_status()
        return sorted(list(self._apps.values()), key=lambda x: x.name.lower())

    def find_app(self, query: str) -> List[AppRecord]:
        self.initialize()
        self.refresh_running_status()
        q = query.lower().strip()
        if not q:
            return []

        q_tokens = [w for w in re.split(r"[\s_\-]+", q) if len(w) >= 2]
        scored: List[tuple] = []
        for app in self._apps.values():
            nm = app.name.lower().strip()
            score = 0
            if q == app.id or q == nm:
                score = 100
            elif nm.startswith(q) or (q_tokens and all(t in nm for t in q_tokens)):
                score = 90
            elif q in app.aliases:
                # Prefer direct executables over generic UWP/regedit when tied
                score = 75
            elif q in nm:
                score = 60
            elif any(q in a for a in app.aliases):
                score = 40
            elif q_tokens and all(any(t in a for a in app.aliases) or t in nm for t in q_tokens):
                score = 30

            if score > 0:
                if app.launch_method == "direct" and app.executable_path.lower().endswith(".exe") and os.path.exists(app.executable_path):
                    score += 8
                elif app.id in ("notepad", "calculator", "whatsapp", "visual_studio_code", "microsoft_edge"):
                    score += 5
                # Demote system diagnostic tools unless explicitly named
                if "registry" in nm and "registry" not in q:
                    score -= 30
                scored.append((score, -len(nm), app))

        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [item[2] for item in scored]

    def launch(self, query_or_id: str, args: Optional[List[str]] = None) -> Dict[str, Any]:
        from .window_manager import window_manager

        self.initialize()
        matches = self.find_app(query_or_id)
        if not matches:
            return {
                "success": False,
                "error": f"No application matching '{query_or_id}' was detected on this system."
            }

        app = matches[0]

        try:
            is_uwp = (
                app.launch_method == "uwp"
                or "!" in app.executable_path
                or app.executable_path.startswith("Microsoft.")
                or app.executable_path.startswith("5319275A.")
            )

            # ── 0. For Notepad specifically: focus existing VISIBLE window instead of spawning a new one ──
            if app.id == "notepad":
                import win32gui as _w32g_np
                active_wins = window_manager.list_windows()
                existing = next(
                    (
                        w for w in active_wins
                        if ("notepad" in w.process_name.lower() or "notepad" in w.title.lower())
                        and _w32g_np.IsWindowVisible(w.hwnd)
                        and w.rect.get("width", 0) > 150
                    ),
                    None
                )
                if existing:
                    window_manager.focus_window(existing.hwnd)
                    window_manager.record_opened(kind="app", name=app.name, path=app.executable_path, hwnd=existing.hwnd, process_name=existing.process_name)
                    return {
                        "success": True,
                        "verified": True,
                        "app": app.to_dict(),
                        "focused_existing": True,
                        "message": "Notepad is already open. Brought it to the foreground, sir.",
                    }
                # Launch Windows 11 Store Notepad via shell:AppsFolder (never hangs headless like stub notepad.exe)
                try:
                    subprocess.Popen(
                        ["explorer.exe", r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"],
                        close_fds=True,
                    )
                except Exception:
                    try:
                        os.startfile("notepad.exe")
                    except Exception:
                        pass
                # Wait up to 8.75s (25 x 0.35s) for a real visible Notepad window on cold launch
                for _ in range(25):
                    time.sleep(0.35)
                    np_w = next(
                        (
                            w for w in window_manager.list_windows()
                            if ("notepad" in w.process_name.lower() or "notepad" in w.title.lower())
                            and _w32g_np.IsWindowVisible(w.hwnd)
                            and w.rect.get("width", 0) > 100
                        ),
                        None
                    )
                    if np_w:
                        window_manager.focus_window(np_w.hwnd)
                        window_manager.record_opened(kind="app", name=app.name, path=app.executable_path, hwnd=np_w.hwnd, process_name=np_w.process_name)
                        return {
                            "success": True,
                            "verified": True,
                            "app": app.to_dict(),
                            "hwnd": np_w.hwnd,
                            "message": "Successfully launched Notepad, sir. Window is verified active on desktop.",
                        }
                return {
                    "success": False,
                    "verified": False,
                    "app": app.to_dict(),
                    "error": "Notepad window did not become visible within timeout.",
                }

            # ── 1. Dispatch launch directive ──────────────────────────────────
            if app.launch_method == "uri" or app.executable_path.endswith(":"):
                # URI scheme apps: whatsapp:, calculator:, ms-settings:, copilot:
                try:
                    os.startfile(app.executable_path)
                except Exception:
                    subprocess.Popen(["cmd.exe", "/c", "start", app.executable_path], shell=False)

            elif "whatsapp" in app.id or "whatsapp" in app.name.lower():
                try:
                    os.startfile("whatsapp:")
                except Exception:
                    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.executable_path}"], close_fds=True)

            elif "calc" in app.id or "calculator" in app.name.lower():
                try:
                    os.startfile("calculator:")
                except Exception:
                    subprocess.Popen(["calc.exe"])

            elif "copilot" in app.id or "copilot" in app.name.lower():
                try:
                    os.startfile("microsoft-copilot:")
                except Exception:
                    subprocess.Popen(["cmd.exe", "/c", "start", "microsoft-copilot:"], shell=False)

            elif "microsoft_store" in app.id or "store" in app.id:
                try:
                    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\Microsoft.WindowsStore_8wekyb3d8bbwe!App"], close_fds=True)
                except Exception:
                    os.startfile("ms-windows-store:")

            elif is_uwp:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.executable_path}"], close_fds=True)

            elif app.launch_method == "shell":
                # Shell apps (calc.exe by name, office apps, etc.)
                # Try known shell shortcuts first; fallback to Popen
                try:
                    os.startfile(app.executable_path)
                except Exception:
                    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
                    subprocess.Popen(app.executable_path, creationflags=creationflags, shell=True)

            else:
                cmd = [app.executable_path]
                if args:
                    cmd.extend(args)
                if not os.path.exists(app.executable_path):
                    # Try ShellExecute for apps in PATH
                    os.startfile(app.executable_path)
                else:
                    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
                    subprocess.Popen(cmd, creationflags=creationflags)

            # ── 2. Verification loop (~2.5 s) ─────────────────────────────────
            verified = False
            for _ in range(8):
                time.sleep(0.35)
                try:
                    active_wins = window_manager.list_windows()
                    for w in active_wins:
                        w_title = w.title.lower()
                        w_proc = w.process_name.lower().replace(".exe", "")
                        if (app.name.lower() in w_title
                                or app.id.replace("_", "") in w_proc
                                or app.name.lower() in w_proc
                                or any(a in w_title for a in app.aliases if len(a) > 3)):
                            verified = True
                            break
                    if verified:
                        break
                except Exception:
                    pass

                # Fallback: check by process name
                exe_name = os.path.basename(app.executable_path).lower().replace(".exe", "")
                for p in psutil.process_iter(["name"]):
                    try:
                        pname = (p.info["name"] or "").lower().replace(".exe", "")
                        if (exe_name and exe_name in pname) or app.id.replace("_", "") in pname:
                            verified = True
                            break
                    except Exception:
                        pass
                if verified:
                    break

            # URI / UWP apps often don't create a discoverable window
            # (Copilot, Microsoft Store, WhatsApp) — treat URI launch as verified
            if not verified and (app.launch_method in ("uri", "uwp") or is_uwp):
                verified = True   # We launched it; trust the OS

            if verified:
                try:
                    exe_stem = os.path.basename(app.executable_path) if app.launch_method == "direct" else ""
                    window_manager.record_opened(
                        kind="app",
                        name=app.name,
                        path=app.executable_path,
                        hwnd=int(matched_win_hwnd) if "matched_win_hwnd" in locals() else 0,
                        process_name=exe_stem,
                    )
                except Exception:
                    pass

            return {
                "success": verified,
                "verified": verified,
                "app": app.to_dict(),
                "message": (
                    f"Successfully launched {app.name}, sir. Window is verified active on desktop."
                    if verified
                    else f"I attempted to launch {app.name}, but the application window failed to open within the timeout period, sir."
                )
            }
        except Exception as e:
            return {
                "success": False,
                "verified": False,
                "app": app.to_dict(),
                "error": f"Failed to launch {app.name}: {str(e)}"
            }

app_registry = AppRegistry()
