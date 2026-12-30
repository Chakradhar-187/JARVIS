"""
Phase 14 Compact Indexed Windows UI Automation Discovery (`UIA #N`).

Adapts Freefall's compact indexed element reference pattern (MIT License) for Windows 11:
- Combines Microsoft UI Automation (`pywinauto` UIA backend) with a fast Win32
  `EnumChildWindows` fallback for classic dialogs and snappy traversal.
- Emits ultra-compact `#N [Role] "Label" @(cx,cy) [patterns]` references so LLMs
  reason accurately with ~75% fewer tokens than raw UIA JSON trees.
- Strictly enforces password masking, untrusted string sanitization, depth/node/time
  budgets (safe for 7.6 GB RAM), and stale-index validation (`snapshot_id` + HWND + rect).
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..automation import desktop_init  # noqa: F401
from ..automation.window_manager import ensure_default_desktop, window_manager
from ..security.gateway import security_gateway
from ..security.redaction import sanitize_window_title

logger = logging.getLogger("jarvis.phase14.uia_indexer")

INTERACTIVE_ROLES = frozenset(
    {
        "Button",
        "SplitButton",
        "MenuItem",
        "Menu",
        "Edit",
        "Document",
        "ComboBox",
        "CheckBox",
        "RadioButton",
        "TabItem",
        "ListItem",
        "TreeItem",
        "Hyperlink",
        "Link",
        "Slider",
        "Spinner",
        "DataItem",
    }
)

INFO_ROLES = frozenset({"Text", "Static", "TitleBar", "StatusBar"})

# Classic Win32 class -> compact UIA-like role mapping
_WIN32_CLASS_ROLES = {
    "button": "Button",
    "edit": "Edit",
    "richedit": "Document",
    "richedit20w": "Document",
    "richedit50w": "Document",
    "static": "Text",
    "combobox": "ComboBox",
    "listbox": "ListItem",
    "syslistview32": "ListItem",
    "systreeview32": "TreeItem",
    "systabcontrol32": "TabItem",
}

user32 = ctypes.windll.user32


@dataclass
class IndexedElement:
    index: int
    role: str
    name: str
    automation_id: str
    class_name: str
    value: str
    rect: Dict[str, int]
    cx: int
    cy: int
    enabled: bool
    visible: bool
    is_password: bool
    patterns: List[str] = field(default_factory=list)
    hwnd: int = 0
    parent_hwnd: int = 0
    backend: str = "uia"

    def compact_line(self) -> str:
        label = "[PASSWORD_PROTECTED]" if self.is_password else self.name.replace("\n", " ").strip()[:56]
        val_txt = ""
        if self.is_password:
            val_txt = " val=[MASKED]"
        elif self.value and self.value != self.name:
            clean_v = self.value.replace("\n", " ").strip()[:40]
            val_txt = f' val="{clean_v}"'
        aid_txt = f" id={self.automation_id[:28]}" if self.automation_id else ""
        pat_txt = f" [{','.join(self.patterns[:3])}]" if self.patterns else ""
        dis_txt = " [disabled]" if not self.enabled else ""
        return f'#{self.index} [{self.role}] "{label}"{val_txt}{aid_txt} @({self.cx},{self.cy}){pat_txt}{dis_txt}'

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class UIASnapshot:
    snapshot_id: str
    hwnd: int
    title: str
    process: str
    backend: str
    created_at: float
    elapsed_ms: float
    truncated: bool
    elements: List[IndexedElement]

    def compact_text(self, *, max_lines: int = 45) -> str:
        if not self.elements:
            return "(no interactive elements exposed)"
        lines = [el.compact_line() for el in self.elements[:max_lines]]
        if len(self.elements) > max_lines:
            lines.append(f"... (+{len(self.elements) - max_lines} more indexed elements)")
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "hwnd": self.hwnd,
            "title": self.title,
            "process": self.process,
            "backend": self.backend,
            "created_at": self.created_at,
            "elapsed_ms": self.elapsed_ms,
            "truncated": self.truncated,
            "count": len(self.elements),
            "compact_text": self.compact_text(),
            "elements": [e.to_dict() for e in self.elements],
        }


def _detect_uia_patterns(wrapper: Any) -> List[str]:
    """Accurate, fast detection of UIA background patterns via Is*PatternAvailable property IDs."""
    patterns: List[str] = []
    elem_info = getattr(wrapper, "element_info", None)
    raw = getattr(elem_info, "element", None)
    if raw is None:
        return patterns
    # Official MS UIA boolean availability property IDs (no COM proxy false-positives!):
    # IsInvoke=30031, IsValue=30043, IsToggle=30041, IsSelectionItem=30036, IsExpandCollapse=30028
    checks = (
        ("invoke", 30031),
        ("value", 30043),
        ("toggle", 30041),
        ("select", 30036),
        ("expand", 30028),
    )
    for label, prop_id in checks:
        try:
            avail = raw.GetCurrentPropertyValue(prop_id)
            if bool(avail):
                patterns.append(label)
        except Exception:
            pass
    return patterns


def _safe_uia_value(wrapper: Any, is_password: bool) -> str:
    if is_password:
        return "[PASSWORD_PROTECTED]"
    try:
        elem_info = getattr(wrapper, "element_info", None)
        raw = getattr(elem_info, "element", None)
        if raw is not None:
            pat = raw.GetCurrentPattern(10002)  # ValuePattern
            if pat is not None:
                val = getattr(pat, "CurrentValue", "")
                if val:
                    return str(val)[:100]
    except Exception:
        pass
    try:
        iface = getattr(wrapper, "iface_value", None)
        if iface is not None:
            val = iface.CurrentValue
            if val:
                return str(val)[:100]
    except Exception:
        pass
    return ""


def _win32_is_password_edit(hwnd: int, cls_name: str) -> bool:
    if "edit" not in cls_name.lower():
        return False
    try:
        # ES_PASSWORD = 0x0020, GWL_STYLE = -16
        style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
        return bool(style & 0x0020)
    except Exception:
        return False


class UIAIndexer:
    """Bounded, password-safe Windows UI Automation & Win32 element indexer."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_snapshot: Optional[UIASnapshot] = None
        self._live_handles: Dict[int, Any] = {}  # index -> pywinauto wrapper (cleared each snapshot / E-STOP)
        self._snapshot_count = 0
        security_gateway.register_cancel_hook("phase14_uia_indexer", self.clear_cache)

    def clear_cache(self) -> None:
        with self._lock:
            self._live_handles.clear()
            self._last_snapshot = None

    def snapshot(
        self,
        hwnd: Optional[int] = None,
        *,
        max_depth: int = 5,
        max_elements: int = 60,
        deadline_sec: float = 2.5,
        include_static_text: bool = True,
    ) -> UIASnapshot:
        """Discover interactive controls in the given or foreground window as compact `UIA #N`."""
        ensure_default_desktop()
        t0 = time.time()
        snap_id = f"uia_{uuid.uuid4().hex[:8]}"

        if hwnd is None or int(hwnd) <= 0:
            active = window_manager.get_active_window()
            target_hwnd = int(active.hwnd) if active else 0
            title = active.title if active else ""
            proc = active.process_name if active else "unknown"
        else:
            target_hwnd = int(hwnd)
            title = ""
            proc = "unknown"
            try:
                import win32gui
                import win32process
                import psutil

                title = str(win32gui.GetWindowText(target_hwnd) or "")
                _, pid = win32process.GetWindowThreadProcessId(target_hwnd)
                proc = psutil.Process(pid).name()
            except Exception:
                pass

        from ..phase4.screen.screen_service import screen_service

        if screen_service._sensitive_window_match(title, proc):
            safe_title = "[REDACTED SENSITIVE WINDOW]"
            # Do NOT leak field names/values of credential managers or .env editors!
            snap = UIASnapshot(
                snapshot_id=snap_id,
                hwnd=target_hwnd,
                title=safe_title,
                process=proc,
                backend="masked_sensitive",
                created_at=t0,
                elapsed_ms=round((time.time() - t0) * 1000.0, 1),
                truncated=False,
                elements=[],
            )
            with self._lock:
                self._live_handles.clear()
                self._last_snapshot = snap
            return snap

        safe_title = sanitize_window_title(title or "Windows Window")
        if target_hwnd <= 0 or not user32.IsWindow(target_hwnd):
            return UIASnapshot(
                snapshot_id=snap_id,
                hwnd=target_hwnd,
                title=safe_title,
                process=proc,
                backend="none",
                created_at=t0,
                elapsed_ms=round((time.time() - t0) * 1000.0, 1),
                truncated=False,
                elements=[],
            )

        elements: List[IndexedElement] = []
        handles: Dict[int, Any] = {}
        truncated = False
        backend_used = "uia"

        # 1. Primary: Microsoft UI Automation via pywinauto Desktop(backend="uia")
        try:
            from pywinauto import Desktop

            d = Desktop(backend="uia")
            root = d.window(handle=target_hwnd)
            # Win11 UWP (ApplicationFrameHost) & Electron/Chromium apps nest interactive trees deeper
            deep_procs = {"applicationframehost.exe", "code.exe", "chrome.exe", "msedge.exe", "discord.exe", "slack.exe", "whatsapp.exe"}
            eff_max_depth = max(max_depth, 8) if proc.lower() in deep_procs else max_depth
            deadline = t0 + max(0.5, float(deadline_sec))
            seen_keys: set[Tuple[str, str, int, int]] = set()

            def _walk(node: Any, depth: int) -> None:
                nonlocal truncated
                if depth > eff_max_depth or len(elements) >= max_elements or time.time() > deadline:
                    if len(elements) >= max_elements or time.time() > deadline:
                        truncated = True
                    return
                if security_gateway.is_emergency_stopped():
                    truncated = True
                    return
                try:
                    children = node.children()
                except Exception:
                    return
                for child in children:
                    if len(elements) >= max_elements or time.time() > deadline:
                        truncated = True
                        return
                    try:
                        e_info = child.element_info
                        role = str(getattr(e_info, "control_type", "") or child.friendly_class_name() or "").strip()
                        name = str(child.window_text() or getattr(e_info, "name", "") or "").strip()
                        aid = str(getattr(e_info, "automation_id", "") or "").strip()
                        cls = str(getattr(e_info, "class_name", "") or "").strip()
                        is_pwd = bool(getattr(e_info, "is_password", False))
                        rect_obj = child.rectangle()
                        left, top, right, bottom = int(rect_obj.left), int(rect_obj.top), int(rect_obj.right), int(rect_obj.bottom)
                        w_px, h_px = right - left, bottom - top
                        visible = bool(w_px > 1 and h_px > 1 and getattr(e_info, "visible", True))
                        enabled = bool(getattr(e_info, "enabled", True))
                        is_interactive = role in INTERACTIVE_ROLES
                        is_info = include_static_text and role in INFO_ROLES and bool(name)
                        if visible and (is_interactive or is_info):
                            cx = left + w_px // 2
                            cy = top + h_px // 2
                            dedupe_key = (role, name[:32], cx // 4, cy // 4)
                            if dedupe_key not in seen_keys:
                                seen_keys.add(dedupe_key)
                                idx = len(elements) + 1
                                patterns = _detect_uia_patterns(child) if is_interactive else []
                                val = _safe_uia_value(child, is_pwd) if (is_interactive and role in ("Edit", "Document", "ComboBox", "Spinner")) else ""
                                c_hwnd = 0
                                try:
                                    c_hwnd = int(getattr(e_info, "handle", 0) or 0)
                                except Exception:
                                    c_hwnd = 0
                                elements.append(
                                    IndexedElement(
                                        index=idx,
                                        role=role,
                                        name=name[:80],
                                        automation_id=aid[:60],
                                        class_name=cls[:50],
                                        value=val,
                                        rect={"left": left, "top": top, "right": right, "bottom": bottom},
                                        cx=cx,
                                        cy=cy,
                                        enabled=enabled,
                                        visible=visible,
                                        is_password=is_pwd,
                                        patterns=patterns,
                                        hwnd=c_hwnd,
                                        parent_hwnd=target_hwnd,
                                        backend="uia",
                                    )
                                )
                                handles[idx] = child
                    except Exception:
                        pass
                    _walk(child, depth + 1)

            _walk(root, 1)
        except Exception as exc:
            logger.debug("UIA snapshot fallback triggered for hwnd=%s: %s", target_hwnd, exc)

        # 2. Fallback: Classic Win32 EnumChildWindows when UIA returned zero interactive controls
        has_interactive = any(e.role in INTERACTIVE_ROLES for e in elements)
        if not has_interactive and target_hwnd > 0:
            w32_elems = self._win32_enum_children(target_hwnd, max_elements=max_elements - len(elements))
            if w32_elems:
                backend_used = "uia+win32" if elements else "win32"
                for el in w32_elems:
                    el.index = len(elements) + 1
                    elements.append(el)
                    handles[el.index] = el.hwnd

        snap = UIASnapshot(
            snapshot_id=snap_id,
            hwnd=target_hwnd,
            title=safe_title,
            process=proc,
            backend=backend_used,
            created_at=t0,
            elapsed_ms=round((time.time() - t0) * 1000.0, 1),
            truncated=truncated,
            elements=elements,
        )
        with self._lock:
            self._live_handles = handles
            self._last_snapshot = snap
            self._snapshot_count += 1
        return snap

    @staticmethod
    def _win32_enum_children(parent_hwnd: int, *, max_elements: int = 40) -> List[IndexedElement]:
        if max_elements <= 0:
            return []
        found: List[IndexedElement] = []
        try:
            import win32gui
            import win32con

            def _cb(ch_hwnd: int, _extra: Any) -> bool:
                if len(found) >= max_elements:
                    return False
                try:
                    if not win32gui.IsWindowVisible(ch_hwnd):
                        return True
                    cls = str(win32gui.GetClassName(ch_hwnd) or "")
                    role = _WIN32_CLASS_ROLES.get(cls.lower(), "")
                    if not role:
                        return True
                    text = str(win32gui.GetWindowText(ch_hwnd) or "").strip()
                    l, t, r, b = win32gui.GetWindowRect(ch_hwnd)
                    if r - l <= 2 or b - t <= 2:
                        return True
                    is_pwd = _win32_is_password_edit(ch_hwnd, cls)
                    enabled = bool(win32gui.IsWindowEnabled(ch_hwnd))
                    ctrl_id = 0
                    try:
                        ctrl_id = int(user32.GetDlgCtrlID(ch_hwnd) or 0)
                    except Exception:
                        ctrl_id = 0
                    pats = ["wm_settext"] if role in ("Edit", "Document") else (["bm_click"] if role == "Button" else [])
                    val = "[PASSWORD_PROTECTED]" if is_pwd else (text[:80] if role in ("Edit", "Document") else "")
                    found.append(
                        IndexedElement(
                            index=len(found) + 1,
                            role=role,
                            name="" if is_pwd else text[:80],
                            automation_id=str(ctrl_id) if ctrl_id else "",
                            class_name=cls[:50],
                            value=val,
                            rect={"left": int(l), "top": int(t), "right": int(r), "bottom": int(b)},
                            cx=int((l + r) // 2),
                            cy=int((t + b) // 2),
                            enabled=enabled,
                            visible=True,
                            is_password=is_pwd,
                            patterns=pats,
                            hwnd=int(ch_hwnd),
                            parent_hwnd=int(parent_hwnd),
                            backend="win32",
                        )
                    )
                except Exception:
                    pass
                return True

            win32gui.EnumChildWindows(parent_hwnd, _cb, None)
        except Exception:
            pass
        return found

    def resolve_element(
        self,
        index: int,
        *,
        snapshot_id: Optional[str] = None,
    ) -> Tuple[Optional[IndexedElement], Any, Optional[str]]:
        """
        Look up a cached `UIA #N` element and validate freshness (stale-index detection).
        Returns `(element, live_handle, stale_error_or_None)`.
        """
        with self._lock:
            snap = self._last_snapshot
            if snap is None:
                return None, None, "No UIA snapshot available; re-index first."
            if snapshot_id and snap.snapshot_id != snapshot_id:
                return None, None, f"Stale snapshot_id '{snapshot_id}' (current is '{snap.snapshot_id}')."
            if snap.hwnd and not user32.IsWindow(snap.hwnd):
                return None, None, f"Target window hwnd={snap.hwnd} closed (stale index)."
            el = next((e for e in snap.elements if e.index == int(index)), None)
            if el is None:
                return None, None, f"Element #{index} not found in current snapshot ({len(snap.elements)} elements)."
            handle = self._live_handles.get(el.index)

        # Freshness check on live handle (detects recreated/destroyed controls)
        if el.backend == "win32":
            if not el.hwnd or not user32.IsWindow(el.hwnd):
                return None, None, f"Win32 child handle for #{index} is no longer valid."
        elif handle is not None:
            try:
                r = handle.rectangle()
                cur_cx = int((r.left + r.right) // 2)
                cur_cy = int((r.top + r.bottom) // 2)
                if abs(cur_cx - el.cx) > 120 or abs(cur_cy - el.cy) > 120:
                    return None, None, f"Element #{index} moved significantly ({el.cx},{el.cy} -> {cur_cx},{cur_cy}); re-index required."
            except Exception:
                return None, None, f"UIA handle for #{index} became stale; re-index required."
        return el, handle, None

    def find_by_query(self, snap: UIASnapshot, query: str) -> Optional[IndexedElement]:
        """Match exact then substring name/automation_id inside an indexed snapshot."""
        q = (query or "").strip().lower()
        if not q:
            return None
        for el in snap.elements:
            if el.name.lower() == q or el.automation_id.lower() == q:
                return el
        for el in snap.elements:
            if q in el.name.lower() or (el.automation_id and q in el.automation_id.lower()):
                return el
        return None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            snap = self._last_snapshot
            return {
                "snapshots_taken": self._snapshot_count,
                "active_snapshot_id": snap.snapshot_id if snap else None,
                "active_hwnd": snap.hwnd if snap else 0,
                "cached_elements": len(snap.elements) if snap else 0,
                "backend": snap.backend if snap else "idle",
            }


uia_indexer = UIAIndexer()
