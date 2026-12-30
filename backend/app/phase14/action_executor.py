"""
Phase 14 Automatic Foreground/Background Action Executor & SendInput (15ms).

Adapts Freefall's `SendInput` 15ms pacing and automatic background-vs-foreground
dispatch strategy (MIT License) for Windows 11:
- Prefers non-disruptive background UIA patterns (`Invoke`, `Value`, `Toggle`,
  `SelectionItem`) and Win32 `WM_SETTEXT` / `BM_CLICK` when supported.
- Automatically escalates to foreground UIA or Win32 `SendInput` (15ms spacing +
  UTF-8/Telugu clipboard paste) when an app requires activation or lacks patterns.
- Reuses Phase 11 single-source-of-truth security blocklists & Phase 5 ApprovalStore.
"""

from __future__ import annotations

import ctypes
import json
import logging
import re
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..phase11.computer_agent import (
    _BLOCKED_SHELL_BINS,
    _DANGEROUS_SHORTCUTS,
    _PRIV_BYPASS_RE,
    _SENSITIVE_DESKTOP_RE,
    _flatten_plan_text,
    computer_agent,
)
from ..security.gateway import security_gateway
from .uia_indexer import IndexedElement, UIASnapshot, uia_indexer

logger = logging.getLogger("jarvis.phase14.action_executor")

SENDINPUT_DELAY_SEC = 0.015  # 15 ms pacing adapted from Freefall

# Win32 SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

WM_SETTEXT = 0x000C
BM_CLICK = 0x00F5

user32 = ctypes.windll.user32

# Apps whose UI trees frequently require foreground focus for synthetic input
_FOREGROUND_PREFERRED_PROCS = frozenset({"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "code.exe", "discord.exe", "slack.exe", "whatsapp.exe"})

# Virtual-key table for common keyboard keys used via SendInput
_VK_MAP = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f11": 0x7A, "f12": 0x7B,
}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _vk_for_key(key: str) -> int:
    k = (key or "").strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1 and k.isascii():
        return ord(k.upper())
    return 0


def _sendinput_key_event(vk: int, *, key_up: bool = False) -> bool:
    try:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki = _KEYBDINPUT(
            wVk=vk,
            wScan=0,
            dwFlags=KEYEVENTF_KEYUP if key_up else 0,
            time=0,
            dwExtraInfo=None,
        )
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        return sent == 1
    except Exception:
        return False


def sendinput_hotkey(keys: List[str], *, pacing_sec: float = SENDINPUT_DELAY_SEC) -> bool:
    """Press & release a key combination cleanly via Win32 SendInput with 15ms pacing."""
    vks = [_vk_for_key(k) for k in keys]
    if not vks or any(v == 0 for v in vks):
        return False
    ok_all = True
    for vk in vks:
        ok_all = _sendinput_key_event(vk, key_up=False) and ok_all
        time.sleep(pacing_sec)
    for vk in reversed(vks):
        ok_all = _sendinput_key_event(vk, key_up=True) and ok_all
        time.sleep(pacing_sec)
    return ok_all


def sendinput_mouse(
    op: str,
    x: int,
    y: int,
    *,
    screen_w: int = 1920,
    screen_h: int = 1080,
    clicks: int = -3,
    pacing_sec: float = SENDINPUT_DELAY_SEC,
) -> bool:
    """Dispatch absolute Win32 SendInput mouse event with 15ms spacing."""
    try:
        abs_x = int(max(0, min(65535, round(x * 65535 / max(1, screen_w - 1)))))
        abs_y = int(max(0, min(65535, round(y * 65535 / max(1, screen_h - 1)))))

        def _send(flags: int, mdata: int = 0) -> bool:
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(
                dx=abs_x,
                dy=abs_y,
                mouseData=wintypes.DWORD(mdata & 0xFFFFFFFF),
                dwFlags=flags,
                time=0,
                dwExtraInfo=None,
            )
            return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1

        if not _send(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE):
            return False
        time.sleep(pacing_sec)
        if op == "move":
            return True
        if op == "scroll":
            return _send(MOUSEEVENTF_WHEEL, clicks * 120)
        if op == "right_click":
            return _send(MOUSEEVENTF_RIGHTDOWN) and (time.sleep(pacing_sec) or True) and _send(MOUSEEVENTF_RIGHTUP)
        n = 2 if op == "double_click" else 1
        ok = True
        for _ in range(n):
            ok = _send(MOUSEEVENTF_LEFTDOWN) and ok
            time.sleep(pacing_sec)
            ok = _send(MOUSEEVENTF_LEFTUP) and ok
            time.sleep(pacing_sec)
        return ok
    except Exception:
        return False


def choose_execution_mode(
    action: str,
    elem: Optional[IndexedElement],
    *,
    process_name: str = "",
    force_foreground: bool = False,
) -> Tuple[str, str]:
    """
    Automatically choose between background (UIA pattern / Win32 message) and
    foreground (activated UIA / SendInput 15ms) automation for Windows compatibility.
    """
    act = (action or "").lower().strip()
    proc = (process_name or "").lower().strip()

    if force_foreground:
        return (
            "foreground_uia" if elem is not None else "foreground_sendinput",
            "Escalated to foreground after background verification detected no change.",
        )

    if act in ("mouse", "keyboard", "scroll"):
        return "foreground_sendinput", f"Action '{act}' requires live cursor/keyboard input stream."

    if act in ("launch", "focus_window", "switch_app", "close_window", "minimize_window", "maximize_window", "restore_window", "wait"):
        return "window_manager", f"Native Win32 window/app control handles '{act}' directly."

    if elem is None:
        return "foreground_sendinput", "No indexed UIA/Win32 control matched; using coordinate/OCR foreground path."

    if elem.backend == "win32" and elem.hwnd:
        if act == "type_index" and "wm_settext" in elem.patterns:
            return "background_win32", "Classic Win32 Edit supports non-disruptive WM_SETTEXT."
        if act == "click_index" and "bm_click" in elem.patterns:
            return "background_win32", "Classic Win32 Button supports non-disruptive BM_CLICK."

    if proc in _FOREGROUND_PREFERRED_PROCS:
        return "foreground_uia", f"Browser/Electron app '{proc}' responds most reliably with foreground activation."

    if act == "click_index" and any(p in elem.patterns for p in ("invoke", "toggle", "select", "expand")):
        return "background_uia", f"UIA control #{elem.index} exposes background pattern ({','.join(elem.patterns)})."

    if act == "type_index" and "value" in elem.patterns:
        return "background_uia", f"UIA control #{elem.index} exposes ValuePattern for background text entry."

    return "foreground_uia", f"Control #{elem.index} lacks guaranteed background pattern; using foreground focus."


class ActionExecutor:
    """Unified safe executor supporting auto FG/BG mode, UIA #N, Win32, SendInput & OCR fallback."""

    @staticmethod
    def _request_approval(action_label: str, description: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        from ..phase11.approval_helper import request_phase11_approval

        return request_phase11_approval(
            source="phase14_intelligent_agent",
            action_label=action_label,
            description=description,
            payload=payload,
            auto_wait=True,
        )

    @staticmethod
    def _try_bg_uia_click(handle: Any, elem: IndexedElement) -> Tuple[bool, str]:
        # Prefer pywinauto's typed UIA COM wrappers (no focus steal!) before raw GetCurrentPattern
        for pat_name, pyw_method in (
            ("invoke", "invoke"),
            ("toggle", "toggle"),
            ("select", "select"),
            ("expand", "expand"),
        ):
            if pat_name in elem.patterns and hasattr(handle, pyw_method):
                try:
                    getattr(handle, pyw_method)()
                    return True, f"Background UIA {pyw_method}() on #{elem.index} '{elem.name}'"
                except Exception as exc:
                    logger.debug("BG UIA wrapper %s() failed on #%d: %s", pyw_method, elem.index, exc)
        raw = getattr(getattr(handle, "element_info", None), "element", None)
        if raw is None:
            return False, "No raw UIA COM element"
        for pat_name, pid, method in (
            ("invoke", 10000, "Invoke"),
            ("toggle", 10015, "Toggle"),
            ("select", 10010, "Select"),
            ("expand", 10005, "Expand"),
        ):
            if pat_name in elem.patterns:
                try:
                    pat = raw.GetCurrentPattern(pid)
                    if pat is not None and hasattr(pat, method):
                        getattr(pat, method)()
                        return True, f"Background UIA {method}() on #{elem.index} '{elem.name}'"
                except Exception as exc:
                    logger.debug("BG UIA %s failed on #%d: %s", method, elem.index, exc)
        return False, "No background UIA click pattern succeeded"

    @staticmethod
    def _try_bg_uia_set_value(handle: Any, elem: IndexedElement, text: str) -> Tuple[bool, str]:
        raw = getattr(getattr(handle, "element_info", None), "element", None)
        if raw is not None and "value" in elem.patterns:
            try:
                pat = raw.GetCurrentPattern(10002)
                if pat is not None and hasattr(pat, "SetValue"):
                    pat.SetValue(str(text))
                    return True, f"Background UIA ValuePattern.SetValue() ({len(text)} chars) on #{elem.index}"
            except Exception as exc:
                logger.debug("BG UIA SetValue failed on #%d: %s", elem.index, exc)
        return False, "Background ValuePattern unavailable or rejected"

    @staticmethod
    def _try_bg_win32_click(elem: IndexedElement) -> Tuple[bool, str]:
        if elem.hwnd and user32.IsWindow(elem.hwnd):
            try:
                user32.PostMessageW(elem.hwnd, BM_CLICK, 0, 0)
                return True, f"Background Win32 BM_CLICK on #{elem.index} hwnd={elem.hwnd}"
            except Exception as exc:
                return False, str(exc)
        return False, "Invalid child hwnd"

    @staticmethod
    def _try_bg_win32_settext(elem: IndexedElement, text: str) -> Tuple[bool, str]:
        if elem.hwnd and user32.IsWindow(elem.hwnd):
            try:
                buf = ctypes.create_unicode_buffer(str(text))
                res = user32.SendMessageW(elem.hwnd, WM_SETTEXT, 0, ctypes.byref(buf))
                return (bool(res), f"Background Win32 WM_SETTEXT ({len(text)} chars) on #{elem.index}")
            except Exception as exc:
                return False, str(exc)
        return False, "Invalid child hwnd"

    def _safe_type_foreground(self, text: str, *, press_enter: bool = False) -> Tuple[bool, str]:
        """Type English or Telugu/Unicode reliably via clipboard paste + SendInput pacing."""
        import pyautogui
        from ..automation.clipboard_service import clipboard_service

        if text:
            clipboard_service.set_text(text)
            time.sleep(SENDINPUT_DELAY_SEC)
            if not sendinput_hotkey(["ctrl", "v"]):
                pyautogui.hotkey("ctrl", "v")
            time.sleep(0.08)
        if press_enter:
            if not sendinput_hotkey(["enter"]):
                pyautogui.press("enter")
            time.sleep(0.08)
        return True, f"Entered {len(text)} UTF-8 chars via foreground clipboard+SendInput"

    def execute(
        self,
        plan: Dict[str, Any],
        snap: Optional[UIASnapshot],
        *,
        screen_size: Tuple[int, int] = (1920, 1080),
        force_foreground: bool = False,
        ocr_boxes: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Execute one planned desktop action with security gating and auto FG/BG selection."""
        import pyautogui
        from ..automation.app_registry import app_registry
        from ..automation.window_manager import window_manager

        if security_gateway.is_emergency_stopped():
            return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Emergency Stop", "note": "Blocked by Emergency Stop."}

        act = str(plan.get("action") or "").lower().strip()
        target = str(plan.get("target") or "").strip()
        phys_w, phys_h = screen_size

        # 1. Hard privilege/credential bypass block (reuses Phase 11 single source of truth)
        blob = _flatten_plan_text(plan) + " " + json.dumps(plan, default=str)
        if _PRIV_BYPASS_RE.search(blob):
            return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Security policy", "note": "Blocked Windows security/UAC/credential access attempt."}

        # 2. Sensitive/destructive action gate -> Phase 5 ApprovalStore
        kb_detail = f"{plan.get('keys', '')} {plan.get('text', '')}" if act == "keyboard" and str(plan.get("op", "")).lower() in ("press", "hotkey") else ""
        sens_blob = f"{act} {target} {kb_detail}"
        if act not in ("ask_clarification", "unsupported", "finish") and _SENSITIVE_DESKTOP_RE.search(sens_blob):
            ap = self._request_approval(
                "computer_sensitive_action",
                f"Perform desktop action '{act}' on '{target or kb_detail.strip()}'",
                {"action": act, "target": target or kb_detail.strip()},
            )
            if not ap.get("approved"):
                return {"ok": False, "blocked": True, "mode_used": "approval_denied", "reason": "Approval required", "note": ap.get("reason", "User approval required.")}

        proc_name = snap.process if snap else ""

        try:
            # --- Window / App Management ---
            if act == "launch":
                t_low = target.lower().strip()
                t_head = re.sub(r"[^a-z0-9._-]", "", (t_low.split()[0] if t_low else ""))
                if t_low in _BLOCKED_SHELL_BINS or t_head in _BLOCKED_SHELL_BINS:
                    return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Blocked shell binary", "note": f"Blocked launching shell/admin binary '{target}'."}
                matches = app_registry.find_app(target)
                if matches:
                    match = matches[0]
                    exe_name = Path(match.executable_path).name.lower() if match.executable_path else ""
                    if exe_name in _BLOCKED_SHELL_BINS or match.name.lower() in _BLOCKED_SHELL_BINS or match.id.lower() in _BLOCKED_SHELL_BINS:
                        return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Blocked shell binary", "note": f"Blocked launching '{match.name}'."}
                    l_res = app_registry.launch(match.name)
                    win_hwnd = 0
                    if l_res.get("success"):
                        for _ in range(10):
                            hits = window_manager.find_windows(target) or window_manager.find_windows(match.name)
                            if hits:
                                win_hwnd = hits[0].hwnd
                                break
                            time.sleep(0.2)
                        window_manager.record_opened("app", match.name, path=match.executable_path or "", hwnd=win_hwnd)
                    return {
                        "ok": bool(l_res.get("success")),
                        "mode_used": "window_manager",
                        "reason": "AppRegistry launch",
                        "note": str(l_res.get("message") or l_res.get("error") or f"Launched '{match.name}'") + (f" (hwnd={win_hwnd})" if win_hwnd else ""),
                    }
                aliases = {
                    "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
                    "notepad": "notepad.exe", "explorer": "explorer.exe", "file explorer": "explorer.exe",
                    "charmap": "charmap.exe", "character map": "charmap.exe",
                }
                safe_bin = re.sub(r"[^a-zA-Z0-9._-]", "", t_low)
                cands = [aliases[t_low]] if t_low in aliases else [safe_bin, f"{safe_bin}.exe"]
                for cand in cands:
                    if not cand or cand.lower() in _BLOCKED_SHELL_BINS:
                        continue
                    resolved = shutil.which(cand)
                    if resolved:
                        subprocess.Popen([resolved])
                        win_hwnd = 0
                        for _ in range(15):
                            time.sleep(0.2)
                            hits = window_manager.find_windows(t_low) or window_manager.find_windows(Path(cand).stem)
                            if hits:
                                win_hwnd = hits[0].hwnd
                                break
                        window_manager.record_opened("app", cand, path=resolved, hwnd=win_hwnd)
                        return {"ok": True, "mode_used": "window_manager", "reason": "System32 safe binary", "note": f"Launched '{cand}' (hwnd={win_hwnd})"}
                return {"ok": False, "mode_used": "window_manager", "reason": "App not found", "note": f"No installed application matched '{target}'."}

            if act in ("focus_window", "switch_app"):
                res = window_manager.focus_window(target)
                time.sleep(0.25)
                return {"ok": bool(res.get("success")), "mode_used": "window_manager", "reason": "Win32 focus", "note": res.get("message") or res.get("error", "")}

            if act == "close_window":
                res = window_manager.close_window(target or "it")
                time.sleep(0.25)
                return {"ok": bool(res.get("success")), "mode_used": "window_manager", "reason": "Win32 WM_CLOSE", "note": res.get("message") or res.get("error", "")}

            if act in ("minimize_window", "maximize_window", "restore_window"):
                fn = getattr(window_manager, act, None)
                res = fn(target) if fn else {"success": False, "error": f"Unsupported {act}"}
                time.sleep(0.2)
                return {"ok": bool(res.get("success")), "mode_used": "window_manager", "reason": f"Win32 {act}", "note": res.get("message") or res.get("error", "")}

            # --- Indexed UIA #N Click ---
            if act == "click_index":
                idx = int(plan.get("index") or 0)
                snap_id = str(plan.get("snapshot_id") or "") or None
                el, handle, stale_err = uia_indexer.resolve_element(idx, snapshot_id=snap_id)
                if stale_err or el is None:
                    return {"ok": False, "stale_index": True, "mode_used": "stale", "reason": stale_err or "Missing element", "note": stale_err or "Element stale."}
                if el.is_password:
                    return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Password field", "note": "Refused automated interaction with password control."}
                mode, mode_reason = choose_execution_mode("click_index", el, process_name=proc_name, force_foreground=force_foreground)
                if mode == "background_win32":
                    ok, note = self._try_bg_win32_click(el)
                    if ok:
                        time.sleep(0.18)
                        return {"ok": True, "mode_used": mode, "reason": mode_reason, "note": note}
                if mode == "background_uia" and handle is not None:
                    ok, note = self._try_bg_uia_click(handle, el)
                    if ok:
                        time.sleep(0.18)
                        return {"ok": True, "mode_used": mode, "reason": mode_reason, "note": note}
                # Foreground escalation / SendInput coordinate click
                if snap and snap.hwnd:
                    window_manager.focus_window(snap.hwnd)
                    time.sleep(0.12)
                if not sendinput_mouse("click", el.cx, el.cy, screen_w=phys_w, screen_h=phys_h):
                    pyautogui.click(x=el.cx, y=el.cy)
                time.sleep(0.18)
                return {
                    "ok": True,
                    "mode_used": "foreground_uia" if mode == "foreground_uia" else "foreground_sendinput",
                    "reason": mode_reason if mode.startswith("foreground") else f"Fallback FG click after BG failed ({mode})",
                    "recovered": not mode.startswith("foreground"),
                    "note": f"Clicked #{el.index} '{el.name}' @({el.cx},{el.cy})",
                }

            # --- Indexed UIA #N Type ---
            if act == "type_index":
                idx = int(plan.get("index") or 0)
                txt = str(plan.get("text") or "")
                press_enter = bool(plan.get("press_enter", False))
                snap_id = str(plan.get("snapshot_id") or "") or None
                el, handle, stale_err = uia_indexer.resolve_element(idx, snapshot_id=snap_id)
                if stale_err or el is None:
                    return {"ok": False, "stale_index": True, "mode_used": "stale", "reason": stale_err or "Missing element", "note": stale_err or "Element stale."}
                if el.is_password:
                    return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Password field", "note": "Refused automated typing into password control."}
                mode, mode_reason = choose_execution_mode("type_index", el, process_name=proc_name, force_foreground=force_foreground)
                if mode == "background_win32" and not press_enter:
                    ok, note = self._try_bg_win32_settext(el, txt)
                    if ok:
                        time.sleep(0.15)
                        return {"ok": True, "mode_used": mode, "reason": mode_reason, "note": note}
                if mode == "background_uia" and handle is not None and not press_enter:
                    ok, note = self._try_bg_uia_set_value(handle, el, txt)
                    if ok:
                        time.sleep(0.15)
                        return {"ok": True, "mode_used": mode, "reason": mode_reason, "note": note}
                # Foreground focus + UTF-8 clipboard paste (handles Telugu + English cleanly!)
                if snap and snap.hwnd:
                    window_manager.focus_window(snap.hwnd)
                    time.sleep(0.12)
                if not sendinput_mouse("click", el.cx, el.cy, screen_w=phys_w, screen_h=phys_h):
                    pyautogui.click(x=el.cx, y=el.cy)
                time.sleep(0.12)
                ok, note = self._safe_type_foreground(txt, press_enter=press_enter)
                return {
                    "ok": ok,
                    "mode_used": "foreground_sendinput",
                    "reason": mode_reason if mode.startswith("foreground") else "Escalated to foreground UTF-8 input",
                    "note": f"#{el.index} '{el.name}': {note}",
                }

            # --- Click by Name (UIA index match -> RapidOCR fallback) ---
            if act == "click_text":
                if snap is not None:
                    hit = uia_indexer.find_by_query(snap, target)
                    if hit is not None:
                        return self.execute(
                            {"action": "click_index", "index": hit.index, "snapshot_id": snap.snapshot_id},
                            snap,
                            screen_size=screen_size,
                            force_foreground=force_foreground,
                        )
                boxes = ocr_boxes if ocr_boxes is not None else []
                q_low = target.lower()
                ocr_hit = next((b for b in boxes if q_low in str(b.get("text", "")).lower()), None)
                if ocr_hit:
                    if snap and snap.hwnd:
                        window_manager.focus_window(snap.hwnd)
                        time.sleep(0.1)
                    if not sendinput_mouse("click", int(ocr_hit["cx"]), int(ocr_hit["cy"]), screen_w=phys_w, screen_h=phys_h):
                        pyautogui.click(x=ocr_hit["cx"], y=ocr_hit["cy"])
                    time.sleep(0.18)
                    return {
                        "ok": True,
                        "mode_used": "foreground_sendinput",
                        "recovered": True,
                        "reason": "UIA miss -> RapidOCR bounding-box fallback",
                        "note": f"OCR clicked '{ocr_hit['text']}' @({ocr_hit['cx']},{ocr_hit['cy']})",
                    }
                return {"ok": False, "mode_used": "none", "reason": "Not found in UIA or OCR", "note": f"Control '{target}' not visible in UIA or OCR."}

            # --- Raw Mouse / Scroll via SendInput 15ms ---
            if act in ("mouse", "scroll"):
                op = "scroll" if act == "scroll" else str(plan.get("op") or "click").lower()
                x = max(4, min(phys_w - 4, int(plan.get("x") or phys_w // 2)))
                y = max(4, min(phys_h - 4, int(plan.get("y") or phys_h // 2)))
                clicks = int(plan.get("clicks") or -3)
                if op == "drag":
                    tx = max(4, min(phys_w - 4, int(plan.get("to_x") or x + 80)))
                    ty = max(4, min(phys_h - 4, int(plan.get("to_y") or y)))
                    pyautogui.moveTo(x, y, duration=0.1)
                    pyautogui.dragTo(tx, ty, duration=0.3, button="left")
                else:
                    if not sendinput_mouse(op, x, y, screen_w=phys_w, screen_h=phys_h, clicks=clicks):
                        if op == "move":
                            pyautogui.moveTo(x, y, duration=0.12)
                        elif op == "scroll":
                            pyautogui.moveTo(x, y)
                            pyautogui.scroll(clicks)
                        elif op == "right_click":
                            pyautogui.click(x=x, y=y, button="right")
                        elif op == "double_click":
                            pyautogui.click(x=x, y=y, clicks=2)
                        else:
                            pyautogui.click(x=x, y=y)
                time.sleep(0.18)
                return {"ok": True, "mode_used": "foreground_sendinput", "reason": "SendInput 15ms mouse", "note": f"Mouse {op} @({x},{y})"}

            # --- Keyboard via SendInput / UTF-8 Clipboard ---
            if act == "keyboard":
                op = str(plan.get("op") or "type").lower()
                if op == "type":
                    ok, note = self._safe_type_foreground(str(plan.get("text") or ""), press_enter=bool(plan.get("press_enter", False)))
                    return {"ok": ok, "mode_used": "foreground_sendinput", "reason": "UTF-8 clipboard+SendInput", "note": note}
                if op == "press":
                    key = str(plan.get("text") or (plan.get("keys") or ["enter"])[0]).lower()
                    if not sendinput_hotkey([key]):
                        pyautogui.press(key)
                    time.sleep(0.1)
                    return {"ok": True, "mode_used": "foreground_sendinput", "reason": "SendInput 15ms key", "note": f"Pressed '{key}'"}
                if op == "hotkey":
                    keys = [str(k).lower().strip() for k in (plan.get("keys") or []) if str(k).strip()]
                    if tuple(keys) in _DANGEROUS_SHORTCUTS:
                        return {"ok": False, "blocked": True, "mode_used": "blocked", "reason": "Dangerous shortcut", "note": f"Blocked restricted OS shortcut {tuple(keys)}."}
                    if not sendinput_hotkey(keys):
                        pyautogui.hotkey(*keys)
                    time.sleep(0.12)
                    return {"ok": True, "mode_used": "foreground_sendinput", "reason": "SendInput 15ms hotkey", "note": f"Pressed {'+'.join(keys)}"}

            if act == "wait":
                sec = max(0.15, min(float(plan.get("seconds") or 0.6), 3.0))
                end_w = time.monotonic() + sec
                while time.monotonic() < end_w:
                    if security_gateway.is_emergency_stopped():
                        return {"ok": False, "blocked": True, "mode_used": "cancelled", "reason": "Emergency Stop", "note": "Interrupted during wait."}
                    time.sleep(0.08)
                return {"ok": True, "mode_used": "window_manager", "reason": "Wait", "note": f"Waited {sec}s"}

            return {"ok": False, "mode_used": "none", "reason": "Unsupported action", "note": f"Unsupported action '{act}'."}
        except Exception as exc:
            return {"ok": False, "mode_used": "error", "reason": "Exception", "note": f"Execution error: {str(exc)[:180]}"}


action_executor = ActionExecutor()
