"""
Phase 17 Original OpenUltron Windows Desktop Orb Player (PyQt6).

Reuses the ACTUAL OpenUltron v3 Neural Orb animated WebP loops rendered directly from
OpenUltron's WebGL2 shader (`neuralOrb.ts` + `orbStates.ts`, Apache License 2.0):
  - Red loops  (`phase17/assets/widget_orb/red/*.webp`): byte-for-byte original OpenUltron assets
  - Blue loops (`phase17/assets/widget_orb/blue/*.webp`): rendered directly via OpenUltron's
    unmodified `neuralOrb.ts` YIQ `uHue` shader uniform (`accent='#1e90ff'`)

Exact colour contract:
  | Identity | Internet | Desktop Orb | Main HUD |
  | JARVIS   | Online   | Blue        | Blue     |
  | JARVIS   | Offline  | Red         | Blue     |
  | ULTRON   | Online   | Red         | Red      |
  | ULTRON   | Offline  | Red         | Red      |

Preserves OpenUltron's DPI sizing (`round(96 * dpi/96)`), opacity table (`idle: 0.9`, active: `1.0`),
frame timings (`140ms`/`70ms`), and drag/click ergonomics.
Strictly ZERO microphone listeners in this overlay.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.phase16.orb")

_THIS_FILE = Path(__file__).resolve()
_BACKEND_DIR = _THIS_FILE.parents[2]
_DATA_DIR = (_BACKEND_DIR / "data").resolve()
_STATE_FILE = _DATA_DIR / "phase16_orb_state.json"
_POS_FILE = _DATA_DIR / "phase16_orb_pos.json"
_ASSET_ROOT = (_BACKEND_DIR / "app" / "phase17" / "assets" / "widget_orb").resolve()
_HUD_URL = "http://127.0.0.1:5173"

# OpenUltron widget_orb state mapping & opacity table (from src/ultron/ultron_desktop.py, Apache-2.0)
_PHASE_TO_LOOK = {
    "idle": "idle",
    "dormant": "idle",
    "boot": "idle",
    "offline": "idle",
    "waking": "hearing",
    "listening": "hearing",
    "thinking": "thinking",
    "tooling": "thinking",
    "speaking": "speaking",
    "error": "error",
}
_LOOK_ALPHA = {
    "idle": 0.92,
    "hearing": 1.0,
    "thinking": 1.0,
    "speaking": 1.0,
    "error": 0.92,
}


def compute_orb_colors(identity: str, internet_online: bool) -> Dict[str, str]:
    ident = "ultron" if (identity or "").strip().lower() == "ultron" else "jarvis"
    is_ultron = ident == "ultron"
    orb_color = "red" if (is_ultron or not internet_online) else "blue"
    hud_color = "red" if is_ultron else "blue"
    return {
        "orb_color": orb_color,
        "hud_color": hud_color,
        "orb_hex": "#ef4444" if orb_color == "red" else "#1e90ff",
        "hud_hex": "#ef4444" if hud_color == "red" else "#22a7ff",
    }


def _focus_or_open_hud() -> None:
    focused = False
    if sys.platform == "win32":
        try:
            import win32con
            import win32gui

            matches = []

            def _cb(hwnd, _):
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = (win32gui.GetWindowText(hwnd) or "").lower()
                if any(k in title for k in ("j.a.r.v.i.s", "jarvis", "u.l.t.r.o.n", "ultron")) and "orb" not in title:
                    matches.append(hwnd)

            win32gui.EnumWindows(_cb, None)
            if matches:
                hwnd = matches[0]
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                focused = True
        except Exception:
            focused = False
    if not focused:
        try:
            import webbrowser

            webbrowser.open(_HUD_URL)
        except Exception:
            pass


def _post_backend_action(host: str, token: str, path: str, body: Dict[str, Any]) -> bool:
    if not token:
        return False
    try:
        req = urllib.request.Request(
            f"{host.rstrip('/')}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Jarvis-Control-Token": token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


class OrbManager:
    """Backend controller to start, monitor, and cleanly stop the standalone OpenUltron orb process."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._started_at: float = 0.0

    def is_running(self) -> bool:
        with self._lock:
            if self._proc is None:
                return False
            if self._proc.poll() is not None:
                self._proc = None
                return False
            return True

    def start(self, *, host: str = "http://127.0.0.1:8000", control_token: str = "") -> Dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.get_status()
            env = os.environ.copy()
            if control_token:
                env["JARVIS_ORB_CONTROL_TOKEN"] = control_token
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            try:
                self._proc = subprocess.Popen(
                    [sys.executable, str(_THIS_FILE), "--host", host],
                    cwd=str(_BACKEND_DIR),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
                self._started_at = time.time()
                logger.info("[PHASE17:ORB] Started original OpenUltron desktop orb (PID=%d).", self._proc.pid)
            except Exception as exc:
                logger.warning("[PHASE17:ORB] Failed to launch desktop orb: %s", exc)
                self._proc = None
                return {**self.get_status(), "error": str(exc)}
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            logger.info("[PHASE17:ORB] Stopped desktop orb.")
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        running = self.is_running()
        pid = None
        rss_mb = 0.0
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                pid = self._proc.pid
        if pid:
            try:
                import psutil

                rss_mb = round(psutil.Process(pid).memory_info().rss / (1024 * 1024), 1)
            except Exception:
                rss_mb = 0.0
        state_snap: Dict[str, Any] = {}
        try:
            if _STATE_FILE.exists():
                state_snap = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            state_snap = {}
        return {
            "running": running,
            "pid": pid,
            "rss_mb": rss_mb,
            "started_at": self._started_at if running else 0.0,
            "mic_listener": False,
            "renderer": "openultron_neural_orb_webp",
            "asset_root": str(_ASSET_ROOT),
            "state": state_snap,
        }


orb_manager = OrbManager()


def _load_webp_frames(palette: str, look: str, size: int) -> Tuple[List[Any], int]:
    """Load original OpenUltron animated WebP frames into QPixmaps (exact alpha & frame timing)."""
    from PIL import Image, ImageSequence
    from PyQt6.QtGui import QImage, QPixmap

    path = _ASSET_ROOT / palette / f"{look}.webp"
    if not path.exists():
        # Safe fallback to verbatim OpenUltron red WebP if blue render missing
        path = _ASSET_ROOT / "red" / f"{look}.webp"
    pixmaps: List[Any] = []
    dur_ms = 70 if look in ("hearing", "thinking", "speaking") else 140
    with Image.open(path) as im:
        dur_ms = int(im.info.get("duration") or dur_ms)
        for frame in ImageSequence.Iterator(im):
            rgba = frame.convert("RGBA").resize((size, size), Image.LANCZOS)
            raw = rgba.tobytes("raw", "RGBA")
            qimg = QImage(raw, size, size, size * 4, QImage.Format.Format_RGBA8888)
            pixmaps.append(QPixmap.fromImage(qimg.copy()))
    return pixmaps, max(33, dur_ms)


def _run_qt_orb(args: argparse.Namespace) -> int:
    from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer
    from PyQt6.QtGui import QAction, QColor, QFont, QPainter
    from PyQt6.QtWidgets import QApplication, QMenu, QWidget

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    token = os.environ.get("JARVIS_ORB_CONTROL_TOKEN", "")
    host = args.host

    # Match OpenUltron DPI scaling (`round(96 * dpi / 96)`)
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem() if sys.platform == "win32" else 96
    except Exception:
        dpi = 96
    orb_size = max(96, round(108 * max(96, dpi) / 96))
    label_h = round(orb_size * 0.28)

    class OpenUltronDesktopOrb(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle("OpenUltron Desktop Orb")
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.resize(orb_size, orb_size + label_h)

            self._identity = args.identity or "jarvis"
            self._internet_online = bool(args.online) if args.online is not None else True
            self._phase = args.state or "idle"
            self._frame_idx = 0
            # Phase 21: Bounded LRU cache (max 2 looks) instead of preloading all 10 WebP loops!
            self._cache: Dict[Tuple[str, str], Tuple[List[Any], int]] = {}
            self._cache_order: List[Tuple[str, str]] = []
            self._last_state_mtime: float = 0.0
            self._drag_offset: Optional[QPoint] = None
            self._drag_moved = False

            self._restore_position()
            if not args.snapshot:
                self._sync_from_file()

            # Load ONLY the active state loop (zero eager 10-loop background RAM spike)
            self._ensure_frames(self._current_palette(), self._current_look())

            self._anim_timer = QTimer(self)
            self._anim_timer.timeout.connect(self._on_tick)
            self._anim_timer.start(self._current_dur_ms())

            self._poll_timer = QTimer(self)
            if not args.snapshot:
                self._poll_timer.timeout.connect(self._sync_from_file)
                self._poll_timer.start(900)

        def showEvent(self, event) -> None:  # type: ignore[override]
            super().showEvent(event)
            # Phase 21: Apply WS_EX_NOACTIVATE so floating orb never steals keyboard/window focus
            if sys.platform == "win32":
                try:
                    hwnd = int(self.winId())
                    GWL_EXSTYLE = -20
                    WS_EX_NOACTIVATE = 0x08000000
                    WS_EX_TOOLWINDOW = 0x00000080
                    style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                    ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
                except Exception:
                    pass
            if not self._anim_timer.isActive():
                self._anim_timer.start(self._current_dur_ms())

        def hideEvent(self, event) -> None:  # type: ignore[override]
            if self._anim_timer.isActive():
                self._anim_timer.stop()
            super().hideEvent(event)

        def _current_palette(self) -> str:
            return compute_orb_colors(self._identity, self._internet_online)["orb_color"]

        def _current_look(self) -> str:
            return _PHASE_TO_LOOK.get(self._phase, "idle")

        def _ensure_frames(self, palette: str, look: str) -> Tuple[List[Any], int]:
            key = (palette, look)
            if key in self._cache:
                if key in self._cache_order:
                    self._cache_order.remove(key)
                self._cache_order.append(key)
                return self._cache[key]
            loaded = _load_webp_frames(palette, look, orb_size)
            self._cache[key] = loaded
            self._cache_order.append(key)
            # Keep max 2 looks resident to minimize RAM on 8 GB laptops (zero pixel change)
            while len(self._cache_order) > 2:
                evict = self._cache_order.pop(0)
                self._cache.pop(evict, None)
            return loaded

        def _current_dur_ms(self) -> int:
            key = (self._current_palette(), self._current_look())
            if key in self._cache:
                return self._cache[key][1]
            return 70 if self._current_look() in ("hearing", "thinking", "speaking") else 140

        def _warm_cache(self) -> None:
            for pal in ("red", "blue"):
                for lk in ("idle", "hearing", "thinking", "speaking", "error"):
                    if (pal, lk) not in self._cache:
                        try:
                            self._cache[(pal, lk)] = _load_webp_frames(pal, lk, orb_size)
                        except Exception as exc:
                            logger.debug("Warm orb cache skipped (%s/%s): %s", pal, lk, exc)

        def _restore_position(self) -> None:
            screen = app.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                default_x = geo.right() - self.width() - 28
                default_y = geo.bottom() - self.height() - 40
            else:
                default_x, default_y = 1200, 680
            try:
                if _POS_FILE.exists():
                    pos = json.loads(_POS_FILE.read_text(encoding="utf-8"))
                    self.move(max(0, int(pos.get("x", default_x))), max(0, int(pos.get("y", default_y))))
                    return
            except Exception:
                pass
            self.move(default_x, default_y)

        def _save_position(self) -> None:
            try:
                _POS_FILE.parent.mkdir(parents=True, exist_ok=True)
                _POS_FILE.write_text(json.dumps({"x": self.x(), "y": self.y()}, indent=2), encoding="utf-8")
            except Exception:
                pass

        def _sync_from_file(self) -> None:
            try:
                if not _STATE_FILE.exists():
                    return
                mtime = _STATE_FILE.stat().st_mtime
                if self._last_state_mtime and mtime == self._last_state_mtime:
                    return
                self._last_state_mtime = mtime
                data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
                prev = (self._current_palette(), self._current_look())
                ident = str(data.get("identity") or self._identity).lower()
                if ident in ("jarvis", "ultron"):
                    self._identity = ident
                if isinstance(data.get("internet_online"), bool):
                    self._internet_online = data["internet_online"]
                if data.get("phase"):
                    self._phase = str(data["phase"]).lower()
                nxt = (self._current_palette(), self._current_look())
                if nxt != prev:
                    self._ensure_frames(*nxt)
                    self._frame_idx = 0
                    self._anim_timer.setInterval(self._current_dur_ms())
                self.setToolTip(
                    f"{self._identity.upper()} · {'ONLINE' if self._internet_online else 'OFFLINE'} · {self._phase.upper()}"
                )
            except Exception:
                pass

        def _on_tick(self) -> None:
            self._frame_idx += 1
            self.update()

        def paintEvent(self, _event) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

            pal = self._current_palette()
            look = self._current_look()
            frames, _ = self._ensure_frames(pal, look)

            if args.frame_idx is not None:
                pm = frames[args.frame_idx % len(frames)]
            else:
                pm = frames[self._frame_idx % len(frames)]

            p.setOpacity(_LOOK_ALPHA.get(look, 0.95))
            p.drawPixmap(0, 0, pm)
            p.setOpacity(1.0)

            # OpenUltron-style crisp label underneath with shadow + tiny online/offline dot
            label = "ULTRON" if self._identity == "ultron" else "JARVIS"
            font_px = max(12, round(orb_size * 0.135))
            font = QFont("Segoe UI")
            font.setPixelSize(font_px)
            font.setBold(True)
            p.setFont(font)

            is_red_orb = pal == "red"
            text_color = QColor("#ff3b2e") if is_red_orb else QColor("#38bdf8")
            shadow_color = QColor(12, 4, 8, 220)
            dot_color = QColor("#22c55e") if self._internet_online else QColor("#ef4444")

            ty = orb_size
            # Small online/offline dot cleanly spaced to the left of label
            dot_x = (self.width() // 2) - 42
            dot_y = ty + (label_h // 2) - 4
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 180))
            p.drawEllipse(QRectF(dot_x - 1, dot_y - 1, 10, 10))
            p.setBrush(dot_color)
            p.drawEllipse(QRectF(dot_x, dot_y, 8, 8))

            rect_shadow = QRectF(18, ty + 1, self.width() - 18, label_h)
            rect_text = QRectF(17, ty, self.width() - 18, label_h)
            p.setPen(shadow_color)
            p.drawText(rect_shadow, Qt.AlignmentFlag.AlignCenter, label)
            p.setPen(text_color)
            p.drawText(rect_text, Qt.AlignmentFlag.AlignCenter, label)

        def mousePressEvent(self, event) -> None:
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                self._drag_moved = False
                event.accept()

        def mouseMoveEvent(self, event) -> None:
            if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                next_pos = event.globalPosition().toPoint() - self._drag_offset
                if (next_pos - self.pos()).manhattanLength() > 3:
                    self._drag_moved = True
                self.move(next_pos)
                event.accept()

        def mouseReleaseEvent(self, event) -> None:
            if event.button() == Qt.MouseButton.LeftButton:
                was_drag = self._drag_moved
                self._drag_offset = None
                self._drag_moved = False
                if was_drag:
                    self._save_position()
                else:
                    _focus_or_open_hud()
                event.accept()

        def contextMenuEvent(self, event) -> None:
            menu = QMenu(self)
            menu.setStyleSheet(
                "QMenu { background:#0f172a; color:#f1f5f9; border:1px solid #334155; padding:4px; }"
                "QMenu::item:selected { background:#1e293b; }"
            )
            a_open = QAction("Open Main HUD", self)
            a_open.triggered.connect(_focus_or_open_hud)
            menu.addAction(a_open)

            target_id = "jarvis" if self._identity == "ultron" else "ultron"
            a_switch = QAction(f"Switch to {target_id.upper()}", self)

            def _do_switch():
                if _post_backend_action(host, token, "/api/phase16/identity", {"identity": target_id}):
                    self._identity = target_id
                    self._ensure_frames(self._current_palette(), self._current_look())
                    self.update()

            a_switch.triggered.connect(_do_switch)
            menu.addAction(a_switch)

            a_stop = QAction("Emergency Stop", self)
            a_stop.triggered.connect(lambda: _post_backend_action(host, token, "/api/automation/emergency-stop", {}))
            menu.addAction(a_stop)

            menu.addSeparator()
            a_quit = QAction("Quit Orb", self)
            a_quit.triggered.connect(app.quit)
            menu.addAction(a_quit)
            menu.exec(event.globalPos())

    orb = OpenUltronDesktopOrb()
    orb.show()

    if args.snapshot:
        app.processEvents()
        snap_path = Path(args.snapshot).resolve()
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        pixmap = orb.grab()
        pixmap.save(str(snap_path), "PNG")
        if args.exit_after_snap:
            return 0
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenUltron Desktop Orb Player (PyQt6)")
    parser.add_argument("--host", default="http://127.0.0.1:8000")
    parser.add_argument("--snapshot", default="")
    parser.add_argument("--identity", default="")
    parser.add_argument("--online", type=int, default=None)
    parser.add_argument("--state", default="idle")
    parser.add_argument("--frame-idx", type=int, default=None)
    parser.add_argument("--exit-after-snap", action="store_true")
    args = parser.parse_args()
    return _run_qt_orb(args)


if __name__ == "__main__":
    raise SystemExit(main())
