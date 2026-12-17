"""
JARVIS Fast Local Intent & Natural Language Automation Dispatcher
Two-Tier Architecture:
- Tier 1: Deterministic Conversational Normalizer & Fuzzy/Regex Matchers (<1ms)
- Tier 2: Low-Latency AI Action Classifier Fallback (~200ms via Groq/Gemini)
Translates conversational user directives (strictly in English) into concrete desktop/browser actions:
WhatsApp messaging, Chrome profiles, YouTube song playback, Windows Calculator,
and all installed Windows desktop applications.
Strict verification: never reports false success.
"""

from . import desktop_init
import re
import json
import time
import logging
from typing import Optional, Dict, Any, Tuple, List
from .app_registry import app_registry
from .window_manager import window_manager
from .browser_manager import browser_manager
from .security_guard import security_guard
from .workflow_engine import workflow_engine
from ..security.gateway import security_gateway
from ..security.audit import audit_logger
from ..security.types import SecurityEventType
from ..security.ssrf import check_ssrf
from ..security.redaction import strip_credentials
from ..config import settings
from .screenshot_service import screenshot_service
from .calculator_automation import calculator_automation
from .math_engine import math_engine
from .whatsapp_automation import whatsapp_automation
from .pending_actions import pending_action_manager
from .youtube_music import youtube_music_manager
from .brightness_control import brightness_controller

try:
    from ..phase4.intent_handler import phase4_intent_handler
except Exception:
    phase4_intent_handler = None

try:
    from .image_generation import image_generation_service
except Exception:
    image_generation_service = None

try:
    from .gmail_service import gmail_service
except Exception:
    gmail_service = None

try:
    from .camera_vision import camera_vision
except Exception:
    camera_vision = None

try:
    from .file_search_service import file_search_service
except Exception:
    file_search_service = None

logger = logging.getLogger("jarvis.intent")

def normalize_directive(text: str) -> str:
    """
    Strips polite speech, filler, and modal auxiliary prefixes so natural spoken
    queries ('Please type hi to Anna', 'Can you open Chrome', 'Could you play Kesariya')
    map cleanly to deterministic action intents.
    """
    s = text.strip()
    prefix_pattern = (
        r"^(?:jarvis|hey jarvis|hello jarvis|hi jarvis|ok jarvis|"
        r"please|kindly|could you please|can you please|would you please|will you please|"
        r"could you|can you|would you|will you|i want you to|i want to|help me to|"
        r"go ahead and|let's|lets)\s+"
    )
    prev = None
    while prev != s:
        prev = s
        s = re.sub(prefix_pattern, "", s, flags=re.IGNORECASE).strip()
    # Strip trailing polite tags
    s = re.sub(r"[,\s]+(?:please|jarvis|sir)$", "", s, flags=re.IGNORECASE).strip()
    return s

COMMON_WEBSITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "instagram": "https://www.instagram.com",
    "reddit": "https://www.reddit.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "amazon": "https://www.amazon.in",
    "netflix": "https://www.netflix.com",
    "chatgpt": "https://chatgpt.com",
    "spotify": "https://open.spotify.com",
    "wikipedia": "https://www.wikipedia.org",
    "leetcode": "https://leetcode.com",
    "linkedin": "https://www.linkedin.com",
    "flipkart": "https://www.flipkart.com",
    "cricbuzz": "https://www.cricbuzz.com",
    "stackoverflow": "https://stackoverflow.com",
    "twitch": "https://www.twitch.tv",
    "discord": "https://discord.com",
    "hotstar": "https://www.hotstar.com",
    "prime video": "https://www.primevideo.com",
    "primevideo": "https://www.primevideo.com",
    "apple": "https://www.apple.com",
    "microsoft": "https://www.microsoft.com",
    "weather": "https://weather.com",
    "quora": "https://www.quora.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "translate": "https://translate.google.com",
    "google translate": "https://translate.google.com",
    "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "sheets": "https://sheets.google.com",
    "slides": "https://slides.google.com",
    "meet": "https://meet.google.com",
    "google meet": "https://meet.google.com",
    "zoom": "https://zoom.us",
    "teams": "https://teams.microsoft.com",
    "microsoft teams": "https://teams.microsoft.com",
    "outlook": "https://outlook.live.com",
    "hotmail": "https://outlook.live.com",
    "onedrive": "https://onedrive.live.com",
    "notion": "https://www.notion.so",
    "canva": "https://www.canva.com",
    "figma": "https://www.figma.com",
    "replit": "https://replit.com",
    "codepen": "https://codepen.io",
    "medium": "https://medium.com",
    "dev.to": "https://dev.to",
    "perplexity": "https://www.perplexity.ai",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "bard": "https://gemini.google.com",
}

# Apps that must ALWAYS open as desktop applications — never routed to Chrome.
# Checked before any website fallback in the intent dispatcher.
FORCE_DESKTOP_APPS = {
    "whatsapp", "wa", "telegram", "tg", "discord", "teams", "skype",
    "zoom", "spotify", "vlc", "notepad", "calculator", "calc",
    "paint", "word", "excel", "powerpoint", "outlook", "onenote",
    "copilot", "store", "microsoft store", "edge", "microsoft edge",
    "visual studio", "vscode", "vs code", "file explorer", "explorer",
    "settings", "task manager", "taskmgr", "cmd", "powershell",
    "adobe photoshop", "photoshop", "adobe acrobat", "acrobat",
}

def extract_chrome_profile(text: str, profiles: list) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Extracts inline profile reference from command, e.g.:
    "open chrome in Work profile" -> profile="Work", remaining="open chrome"
    "open Work account in chrome" -> profile="Work", remaining="open chrome"
    "open chrome with profile 1" -> profile="1", remaining="open chrome"
    "open chrome with Personal account" -> profile="Personal", remaining="open chrome"
    """
    tl = text.lower()
    # 1. Check patterns like "using/with/in [profile] profile/account"
    m = re.search(r"(?:using|with|in)\s+(?:my\s+)?([a-zA-Z0-9\s\.\-_@]+?)(?:'s)?\s*(?:profile|account|gmail)", tl)
    if m:
        q = m.group(1).strip()
        matched = pending_action_manager.match_profile(q, profiles)
        if matched:
            cleaned = re.sub(r"(?:using|with|in)\s+(?:my\s+)?([a-zA-Z0-9\s\.\-_@]+?)(?:'s)?\s*(?:profile|account|gmail)", "", text, flags=re.IGNORECASE).strip()
            return matched, cleaned

    # 2. Check "open [profile] account/profile in chrome" or "[profile] account in chrome"
    m = re.search(r"^(?:(?:open|launch)\s+)?(?:my\s+)?([a-zA-Z0-9\s\.\-_@]+?)(?:'s)?\s*(?:profile|account|gmail)(?:\s+(?:in|on|with)\s+chrome)?", tl)
    if m:
        q = m.group(1).strip()
        if q not in ["chrome", "browser", "google"]:
            matched = pending_action_manager.match_profile(q, profiles)
            if matched:
                return matched, "open chrome"

    # 3. Check configured user profile aliases & preferred Chrome profile
    for alias, tgt_hint in settings.PROFILE_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", tl) and ("chrome" in tl or "account" in tl or "profile" in tl or "browser" in tl):
            matched = pending_action_manager.match_profile(tgt_hint, profiles)
            if matched:
                cleaned = re.sub(rf"\b{re.escape(alias)}(?:'s)?\s*(?:profile|account)?\b", "", text, flags=re.IGNORECASE).strip()
                return matched, cleaned
    if settings.PREFERRED_CHROME_PROFILE:
        pref = settings.PREFERRED_CHROME_PROFILE.lower()
        if re.search(rf"\b{re.escape(pref)}\b", tl) and ("chrome" in tl or "account" in tl or "profile" in tl or "browser" in tl):
            matched = pending_action_manager.match_profile(pref, profiles)
            if matched:
                cleaned = re.sub(rf"\b{re.escape(pref)}(?:'s)?\s*(?:profile|account)?\b", "", text, flags=re.IGNORECASE).strip()
                return matched, cleaned

    # 4. Direct profile name mention with chrome or profile: "open chrome [profile]" or "[profile] chrome"
    for p in profiles:
        pname = p.get("name", "").lower().strip()
        # Require length >= 3 to avoid matching single letters like 'k'
        if pname and len(pname) >= 3 and re.search(rf"\b{re.escape(pname)}\b", tl):
            if "chrome" in tl or "account" in tl or "profile" in tl:
                matched = pending_action_manager.match_profile(pname, profiles)
                if matched:
                    return matched, re.sub(rf"\b{re.escape(pname)}\b", "", text, flags=re.IGNORECASE).strip()

    return None, text

class IntentDispatcher:
    def __init__(self):
        import threading
        self._notepad_lock = threading.RLock()
        self._reply_lock = threading.RLock()
        self._last_assistant_reply: str = ""

    def record_assistant_reply(self, text: str) -> None:
        """Store the latest substantial AI reply/code so follow-ups like 'in notepad' always work."""
        cleaned = (text or "").strip()
        if not cleaned or len(cleaned) < 12:
            return
        with self._reply_lock:
            self._last_assistant_reply = cleaned

    def _extract_previous_content_from_history(self, history: Optional[List[Dict[str, str]]] = None) -> Optional[str]:
        """
        Extract clean code blocks (or full explanatory text) from the latest meaningful
        assistant message in `history`, falling back to `_last_assistant_reply`.
        """
        def _clean_candidate(raw: str) -> str:
            raw_s = (raw or "").strip()
            if not raw_s:
                return ""
            # Prefer fenced code blocks when present (combine multiple blocks cleanly if any)
            code_blocks = re.findall(r"```[a-zA-Z0-9_+#.-]*\s*\n(.*?)```", raw_s, re.DOTALL)
            if code_blocks:
                return "\n\n".join(b.strip("\r\n") for b in code_blocks if b.strip())
            return raw_s

        trivial_prefixes = (
            "notepad is now open",
            "notepad is already open",
            "successfully launched",
            "opening ",
            "screen brightness set",
            "speaker volume set",
            "i have closed",
            "whatsapp is now open",
        )
        candidates: List[str] = []
        for msg in reversed(history or []):
            if (msg.get("role") or "").lower() not in ("assistant", "model"):
                continue
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            if len(content) < 120 and content.lower().startswith(trivial_prefixes):
                continue
            candidates.append(content)

        # First pass: prefer any assistant reply containing code
        for cand in candidates:
            if "```" in cand:
                extracted = _clean_candidate(cand)
                if extracted:
                    return extracted
        if candidates:
            return _clean_candidate(candidates[0])

        with self._reply_lock:
            if self._last_assistant_reply:
                return _clean_candidate(self._last_assistant_reply)
        return None

    def _write_raw_to_notepad(self, content: str, label: str = "content") -> Dict[str, Any]:
        """Launch/focus Windows Notepad and inject verbatim content with verified readback."""
        import time as _nt
        raw_content = (content or "").strip("\r\n")
        if not raw_content:
            return {
                "handled": True,
                "action": "notepad_write",
                "success": False,
                "speech_response": "I did not find any content to write into Notepad, sir.",
            }

        np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
        if not np_win:
            app_registry.launch("notepad")
            for _ in range(12):
                _nt.sleep(0.35)
                np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
                if np_win:
                    break

        if not np_win:
            return {
                "handled": True,
                "action": "notepad_write",
                "success": False,
                "speech_response": "I could not open a visible Notepad window to write the text, sir.",
            }

        if np_win.is_minimized:
            window_manager.restore_window(np_win.hwnd)
            _nt.sleep(0.25)
        window_manager.focus_window(np_win.hwnd)
        window_manager.record_opened(kind="app", name="Notepad", hwnd=np_win.hwnd, process_name=np_win.process_name)
        _nt.sleep(0.3)
        np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
        if not np_win:
            return {
                "handled": True,
                "action": "notepad_write",
                "success": False,
                "speech_response": "Notepad window disappeared while focusing, sir.",
            }

        # Check existing buffer: if empty replace cleanly, if non-empty separate onto new line
        cur_txt, cur_len = self._read_notepad_text(np_win, edit_hwnd, cx, cy)
        payload = ("\n" + raw_content) if (cur_txt and cur_txt.strip()) else raw_content
        ok, pasted_len = self._inject_notepad_buffer(np_win, edit_hwnd, cx, cy, payload, replace_all=False)
        if not ok or pasted_len == 0:
            return {
                "handled": True,
                "action": "notepad_write",
                "success": False,
                "speech_response": "I opened Notepad, sir, but Windows prevented typing into the editor area.",
            }
        return {
            "handled": True,
            "action": "notepad_write",
            "success": True,
            "char_count": len(raw_content),
            "speech_response": f"I have written {label} into Notepad, sir.",
        }

    @staticmethod
    def _parse_duration_seconds(text: str, default_seconds: int = 10) -> int:
        """
        Parse natural English durations into exact total seconds:
        e.g. '30 seconds', '1 minute', '2 mins 15 secs', 'half a minute', 'twenty seconds'.
        """
        low = (text or "").lower()
        if "half a minute" in low or "half minute" in low:
            return 30
        if "quarter minute" in low:
            return 15

        word_nums = {
            "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15,
            "twenty": 20, "twenty five": 25, "twenty-five": 25, "thirty": 30,
            "forty": 40, "forty five": 45, "forty-five": 45, "fifty": 50,
            "sixty": 60, "ninety": 90,
        }
        # Normalize hyphenated / spoken numbers right before unit words
        norm = low
        for w, val in sorted(word_nums.items(), key=lambda kv: -len(kv[0])):
            norm = re.sub(rf"\b{re.escape(w)}\b(?=\s+(?:minutes?|mins?|min|seconds?|secs?|sec)\b)", str(val), norm)

        total = 0
        matched_any = False
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|min|m)\b", norm):
            total += int(round(float(m.group(1)) * 60))
            matched_any = True
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|sec|s)\b", norm):
            total += int(round(float(m.group(1))))
            matched_any = True

        if not matched_any:
            bare_num = re.search(r"\b(\d+)\b", norm)
            if bare_num:
                return max(1, int(bare_num.group(1)))
            return default_seconds

        return max(1, total)

    @staticmethod
    def _find_notepad_window_and_editor():
        """Locate visible Notepad window, preferred editor child HWND, and editor center coords."""
        import win32gui as _w32gui
        active_wins = window_manager.list_windows()
        np_win = next(
            (
                w for w in active_wins
                if ("notepad" in w.process_name.lower() or "notepad" in w.title.lower())
                and _w32gui.IsWindowVisible(w.hwnd)
                and w.rect.get("width", 0) > 150
            ),
            None,
        )
        if not np_win:
            return None, 0, 0, 0

        editor_rects = []
        def _cb(ch, _):
            try:
                cls = _w32gui.GetClassName(ch)
                if cls in ("RichEditD2DPT", "Edit", "NotepadTextBox") and _w32gui.IsWindowVisible(ch):
                    r = _w32gui.GetWindowRect(ch)
                    if (r[2] - r[0]) > 50 and (r[3] - r[1]) > 50:
                        editor_rects.append((cls, ch, r))
            except Exception:
                pass
            return True
        try:
            _w32gui.EnumChildWindows(np_win.hwnd, _cb, None)
        except Exception:
            pass

        editor_rects.sort(key=lambda x: {"RichEditD2DPT": 0, "Edit": 1, "NotepadTextBox": 2}.get(x[0], 3))
        if editor_rects:
            _, edit_hwnd, er = editor_rects[0]
            cx = (er[0] + er[2]) // 2
            cy = (er[1] + er[3]) // 2
        else:
            edit_hwnd = 0
            r = np_win.rect
            cx = r.get("left", 0) + r.get("width", 400) // 2
            cy = r.get("top", 0) + r.get("height", 300) // 2
        return np_win, edit_hwnd, cx, cy

    def _read_notepad_text(self, np_win, edit_hwnd: int, cx: int, cy: int) -> Tuple[Optional[str], int]:
        """
        Read current Notepad text safely under lock.
        Attempts direct Win32 WM_GETTEXT buffer read first; falls back to atomic
        clipboard-preserving Ctrl+A + Ctrl+C on Win11 RichEditD2DPT controls.
        """
        import ctypes
        import pyautogui as _pag, pyperclip as _clip, time as _t
        import win32gui as _w32gui, win32con as _w32con

        with self._notepad_lock:
            wm_len = -1
            if edit_hwnd:
                try:
                    wm_len = int(_w32gui.SendMessage(edit_hwnd, _w32con.WM_GETTEXTLENGTH, 0, 0))
                    if wm_len == 0:
                        return "", 0
                    if wm_len > 0:
                        buf = ctypes.create_unicode_buffer(wm_len + 2)
                        copied = ctypes.windll.user32.SendMessageW(
                            int(edit_hwnd), int(_w32con.WM_GETTEXT), wm_len + 2, ctypes.addressof(buf)
                        )
                        if copied > 0 and buf.value:
                            return buf.value.replace("\r\n", "\n"), wm_len
                except Exception:
                    pass

            window_manager.focus_window(np_win.hwnd)
            _t.sleep(0.22)
            _pag.click(cx, cy)
            _t.sleep(0.12)

            prev_clip = None
            try:
                prev_clip = _clip.paste()
            except Exception:
                prev_clip = None

            sentinel = "__JARVIS_NOTEPAD_EMPTY_SENTINEL__"
            try:
                _clip.copy(sentinel)
                _t.sleep(0.05)
                _pag.hotkey("ctrl", "a")
                _t.sleep(0.09)
                _pag.hotkey("ctrl", "c")
                _t.sleep(0.18)
                captured = _clip.paste()
                if captured == sentinel:
                    _pag.hotkey("ctrl", "a")
                    _t.sleep(0.1)
                    _pag.hotkey("ctrl", "c")
                    _t.sleep(0.2)
                    captured = _clip.paste()
                if captured == sentinel:
                    return ("", 0) if wm_len <= 0 else (None, wm_len)
                return captured.replace("\r\n", "\n"), (wm_len if wm_len >= 0 else len(captured))
            finally:
                if prev_clip is not None and prev_clip != sentinel:
                    try:
                        _clip.copy(prev_clip)
                    except Exception:
                        pass

    def _inject_notepad_buffer(
        self,
        np_win,
        edit_hwnd: int,
        cx: int,
        cy: int,
        text: str,
        replace_all: bool = False,
    ) -> Tuple[bool, int]:
        """
        Synchronously inject text into Notepad without permanently overwriting the user's clipboard.
        Attempts direct Win32 WM_SETTEXT/EM_REPLACESEL when supported and verifies length;
        seamlessly falls back to atomic clipboard-preserving paste on Win11 WinUI RichEditD2DPT.
        """
        import ctypes
        import pyautogui as _pag, pyperclip as _clip, time as _t
        import win32gui as _w32gui, win32con as _w32con

        with self._notepad_lock:
            win_text = (text or "").replace("\r\n", "\n")

            def _read_len() -> int:
                if not edit_hwnd:
                    return -1
                try:
                    return int(_w32gui.SendMessage(edit_hwnd, _w32con.WM_GETTEXTLENGTH, 0, 0))
                except Exception:
                    return -1

            before_len = _read_len()

            # 1. Try direct Win32 buffer manipulation when edit_hwnd is available
            if edit_hwnd and win_text is not None:
                try:
                    crlf_text = win_text.replace("\n", "\r\n")
                    if replace_all:
                        _w32gui.SendMessage(edit_hwnd, _w32con.WM_SETTEXT, 0, crlf_text)
                    else:
                        end_pos = max(0, before_len) if before_len >= 0 else 0
                        _w32gui.SendMessage(edit_hwnd, _w32con.EM_SETSEL, end_pos, end_pos)
                        _w32gui.SendMessage(edit_hwnd, _w32con.EM_REPLACESEL, 1, crlf_text)
                    _t.sleep(0.08)
                    post_len = _read_len()
                    if replace_all:
                        if (not win_text and post_len == 0) or (win_text and post_len >= max(1, len(win_text) - 2)):
                            logger.debug(f"[NOTEPAD] Direct WM_SETTEXT verified (len={post_len}).")
                            return True, post_len
                    elif win_text and before_len >= 0 and post_len >= before_len + max(1, len(win_text) // 2):
                        logger.debug(f"[NOTEPAD] Direct EM_REPLACESEL verified ({before_len} -> {post_len}).")
                        return True, post_len
                except Exception:
                    pass

            # 2. Verified Win11 WinUI atomic clipboard-preserving injection fallback
            window_manager.focus_window(np_win.hwnd)
            _t.sleep(0.22)
            _pag.click(cx, cy)
            _t.sleep(0.12)

            if replace_all:
                _pag.hotkey("ctrl", "a")
                _t.sleep(0.08)
            else:
                _pag.hotkey("ctrl", "end")
                _t.sleep(0.08)

            if not win_text:
                _pag.press("backspace")
                _t.sleep(0.22)
                after_len = _read_len()
                if after_len > 0:
                    _pag.hotkey("ctrl", "a")
                    _t.sleep(0.08)
                    _pag.press("delete")
                    _t.sleep(0.18)
                    after_len = _read_len()
                return True, after_len

            prev_clip = None
            try:
                prev_clip = _clip.paste()
            except Exception:
                prev_clip = None

            try:
                _clip.copy(win_text)
                _t.sleep(0.06)
                if _clip.paste() != win_text:
                    _t.sleep(0.08)
                    _clip.copy(win_text)
                    _t.sleep(0.08)

                _pag.hotkey("ctrl", "v")
                _t.sleep(0.32)
                after_len = _read_len()

                if after_len == 0:
                    window_manager.focus_window(np_win.hwnd)
                    _t.sleep(0.22)
                    _pag.click(cx, cy)
                    _t.sleep(0.15)
                    _clip.copy(win_text)
                    _t.sleep(0.08)
                    _pag.hotkey("ctrl", "v")
                    _t.sleep(0.32)
                    after_len = _read_len()

                if replace_all:
                    _pag.press("right")
                if after_len == 0:
                    return False, 0
                return True, after_len
            finally:
                if prev_clip is not None:
                    try:
                        _clip.copy(prev_clip)
                    except Exception:
                        pass

    def _write_notepad_full_text(self, np_win, edit_hwnd: int, cx: int, cy: int, new_text: str) -> Tuple[bool, int]:
        """Replace Notepad editor content with new_text and verify state."""
        return self._inject_notepad_buffer(np_win, edit_hwnd, cx, cy, new_text, replace_all=True)

    def _move_notepad_next_line(self, optional_text: str = "") -> Dict[str, Any]:
        """Move the Notepad cursor to a new next line and optionally write text there, verifying buffer change."""
        import pyautogui as _pag, time as _t
        import win32gui as _w32gui, win32con as _w32con

        np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
        if not np_win:
            return {
                "handled": True,
                "action": "notepad_next_line",
                "success": False,
                "speech_response": "Notepad is not open right now, sir. Please open Notepad first.",
            }

        opt = (optional_text or "").strip()
        with self._notepad_lock:
            def _wm_len() -> int:
                if not edit_hwnd:
                    return -1
                try:
                    return int(_w32gui.SendMessage(edit_hwnd, _w32con.WM_GETTEXTLENGTH, 0, 0))
                except Exception:
                    return -1

            before_text, _ = self._read_notepad_text(np_win, edit_hwnd, cx, cy)
            wm_before = _wm_len()

            window_manager.focus_window(np_win.hwnd)
            _t.sleep(0.18)
            _pag.click(cx, cy)
            _t.sleep(0.08)
            _pag.hotkey("ctrl", "end")
            _t.sleep(0.06)
            _pag.press("enter")
            _t.sleep(0.15)

            if opt:
                ok, after_len = self._inject_notepad_buffer(np_win, edit_hwnd, cx, cy, opt, replace_all=False)
                if ok:
                    return {
                        "handled": True,
                        "action": "notepad_next_line",
                        "success": True,
                        "speech_response": f"Moved to the next line in Notepad and wrote '{opt}', sir.",
                    }
                return {
                    "handled": True,
                    "action": "notepad_next_line",
                    "success": False,
                    "speech_response": "I moved the cursor, but could not verify that the new text appeared in Notepad, sir.",
                }

            wm_after = _wm_len()
            if wm_before >= 0 and wm_after > wm_before:
                return {
                    "handled": True,
                    "action": "notepad_next_line",
                    "success": True,
                    "speech_response": "Cursor moved to the next line in Notepad, sir.",
                }

            after_text, _ = self._read_notepad_text(np_win, edit_hwnd, cx, cy)
            if after_text is not None and before_text is not None and len(after_text) > len(before_text):
                return {
                    "handled": True,
                    "action": "notepad_next_line",
                    "success": True,
                    "speech_response": "Cursor moved to the next line in Notepad, sir.",
                }

            return {
                "handled": True,
                "action": "notepad_next_line",
                "success": False,
                "speech_response": "I attempted to press Enter in Notepad, sir, but could not verify a new line was added.",
            }

    def _handle_notepad_delete(self, t: str, tl: str) -> Optional[Dict[str, Any]]:
        """Handle deleting text, removing line ranges, first/last lines, or clearing Notepad."""
        t = t.rstrip(" .?!,")
        tl = t.lower()
        if re.search(r"\b(?:file|files|folder|folders|document|reminder|reminders|task|tasks|memory|memories|whatsapp|email|mail)\b", tl):
            return None

        mode = None
        arg1: Any = None
        arg2: Any = None

        # Clear all Notepad content
        clear_m = re.search(
            r"^(?:clear|erase|empty|wipe)\s+(?:all\s+(?:the\s+)?text\s+(?:in|from)\s+)?(?:the\s+)?notepad(?:\s+(?:text|content|editor|window|all))?$"
            r"|^(?:delete|remove|clear|erase)\s+(?:all\s+(?:the\s+)?text|everything)(?:\s+(?:in|from|on)\s+notepad)?$",
            tl, re.IGNORECASE,
        )
        if clear_m:
            mode = "clear"

        # Remove / Delete line range or single line ("remove from line 5 to line 12", "delete lines 3 to 8", "delete line 4")
        if mode is None:
            range_m = re.search(
                r"^(?:remove|delete|erase|cut)\s+(?:(?:from|between)\s+)?lines?\s+(\d+)"
                r"(?:\s*(?:to|through|thru|-|and)\s*(?:line\s+)?(\d+))?(?:\s+(?:in|from|of)\s+notepad)?$",
                tl, re.IGNORECASE,
            )
            if range_m:
                mode = "line_range"
                a = int(range_m.group(1))
                b = int(range_m.group(2)) if range_m.group(2) else a
                arg1, arg2 = (min(a, b), max(a, b))

        # Remove / Delete first or last N lines
        if mode is None:
            fl_m = re.search(
                r"^(?:remove|delete|erase)\s+(?:the\s+)?(first|last)(?:\s+(\d+))?\s+lines?(?:\s+(?:in|from)\s+notepad)?$",
                tl, re.IGNORECASE,
            )
            if fl_m:
                mode = "first_last"
                arg1 = fl_m.group(1).lower()
                arg2 = int(fl_m.group(2)) if fl_m.group(2) else 1

        # Remove / Delete specific text or phrase in Notepad
        if mode is None:
            txt_m = re.search(
                r"^(?:remove|delete|erase)\s+(?:the\s+(?:text|word|words|phrase|sentence|line)\s+)?(.+?)\s+(?:from|in)\s+notepad$",
                t, re.IGNORECASE,
            )
            if txt_m:
                mode = "text"
                arg1 = txt_m.group(1).strip().strip("\"'")
            else:
                txt_m2 = re.search(
                    r"^(?:remove|delete|erase)\s+(?:the\s+(?:text|word|words|phrase|sentence)\s+)(.+)$",
                    t, re.IGNORECASE,
                )
                if txt_m2:
                    mode = "text"
                    arg1 = txt_m2.group(1).strip().strip("\"'")
                else:
                    # Fallback when Notepad is currently open on desktop and user says bare "remove <text>"
                    txt_m3 = re.search(r"^(?:remove|delete|erase)\s+(.+)$", t, re.IGNORECASE)
                    if txt_m3 and not re.search(r"\b(?:chrome|window|tab|app|application|history)\b", tl):
                        if self._find_notepad_window_and_editor()[0] is not None:
                            mode = "text"
                            arg1 = txt_m3.group(1).strip().strip("\"'")

        if mode is None:
            return None

        np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
        if not np_win:
            return {
                "handled": True,
                "action": "notepad_delete",
                "success": False,
                "speech_response": "Notepad is not open right now, sir. Please open Notepad first.",
            }

        if mode == "clear":
            def _do_clear():
                ok, _ = self._write_notepad_full_text(np_win, edit_hwnd, cx, cy, "")
                return {
                    "handled": True,
                    "action": "notepad_clear",
                    "success": ok,
                    "speech_response": (
                        "I have cleared all text in Notepad, sir."
                        if ok else "I could not clear Notepad cleanly, sir."
                    ),
                }
            return security_gateway.execute_guarded(
                "notepad_clear",
                {"target": "notepad"},
                _do_clear,
                source="intent_dispatcher",
            )

        current_text, orig_len = self._read_notepad_text(np_win, edit_hwnd, cx, cy)
        if current_text is None:
            return {
                "handled": True,
                "action": "notepad_delete",
                "success": False,
                "speech_response": "I could not read the current text inside Notepad, sir.",
            }
        if not current_text:
            return {
                "handled": True,
                "action": "notepad_delete",
                "success": False,
                "speech_response": "Notepad is already empty, sir.",
            }

        lines = current_text.split("\n")
        total_lines = len(lines)

        if mode == "line_range":
            start_ln, end_ln = arg1, arg2
            if start_ln < 1 or start_ln > total_lines:
                return {
                    "handled": True,
                    "action": "notepad_delete_lines",
                    "success": False,
                    "speech_response": (
                        f"Notepad currently has {total_lines} line(s), sir, so line {start_ln} does not exist."
                    ),
                }
            clamped_end = min(end_ln, total_lines)
            remaining = lines[: start_ln - 1] + lines[clamped_end:]
            new_text = "\n".join(remaining)
            desc = f"line {start_ln}" if start_ln == clamped_end else f"lines {start_ln} to {clamped_end}"
            def _do_del_range():
                ok, _ = self._write_notepad_full_text(np_win, edit_hwnd, cx, cy, new_text)
                if not ok:
                    return {
                        "handled": True,
                        "action": "notepad_delete_lines",
                        "success": False,
                        "speech_response": "Failed to update Notepad after removing lines, sir.",
                    }
                return {
                    "handled": True,
                    "action": "notepad_delete_lines",
                    "success": True,
                    "removed_range": [start_ln, clamped_end],
                    "remaining_lines": len(remaining),
                    "speech_response": f"Removed {desc} from Notepad, sir. {len(remaining)} line(s) remain.",
                }
            return security_gateway.execute_guarded(
                "notepad_delete",
                {"start_line": start_ln, "end_line": clamped_end, "spec": desc},
                _do_del_range,
                source="intent_dispatcher",
            )

        if mode == "first_last":
            which, count = arg1, max(1, arg2)
            if which == "first":
                remaining = lines[count:]
            else:
                remaining = lines[:-count] if count < total_lines else []
            new_text = "\n".join(remaining)
            def _do_del_fl():
                ok, _ = self._write_notepad_full_text(np_win, edit_hwnd, cx, cy, new_text)
                return {
                    "handled": True,
                    "action": "notepad_delete_lines",
                    "success": ok,
                    "speech_response": (
                        f"Removed the {which} {min(count, total_lines)} line(s) from Notepad, sir."
                        if ok else "Failed to remove lines from Notepad, sir."
                    ),
                }
            return security_gateway.execute_guarded(
                "notepad_delete",
                {"which": which, "count": count, "spec": f"{which} {count} lines"},
                _do_del_fl,
                source="intent_dispatcher",
            )

        # mode == "text"
        target_str = arg1
        if not target_str:
            return {
                "handled": True,
                "action": "notepad_delete_text",
                "success": False,
                "speech_response": "Please specify which text you want me to remove from Notepad, sir.",
            }
        if target_str in current_text:
            new_text = current_text.replace(target_str, "")
        else:
            pattern = re.compile(re.escape(target_str), re.IGNORECASE)
            if not pattern.search(current_text):
                return {
                    "handled": True,
                    "action": "notepad_delete_text",
                    "success": False,
                    "speech_response": f"I could not find \"{target_str}\" in Notepad, sir.",
                }
            new_text = pattern.sub("", current_text)

        # Clean double spaces or leftover blank lines on edited lines cleanly
        new_text = re.sub(r"[ \t]{2,}", " ", new_text)
        new_text = re.sub(r"\n{3,}", "\n\n", new_text).strip("\n")
        def _do_del_text():
            ok, _ = self._write_notepad_full_text(np_win, edit_hwnd, cx, cy, new_text)
            return {
                "handled": True,
                "action": "notepad_delete_text",
                "success": ok,
                "speech_response": (
                    f"Removed \"{target_str}\" from Notepad, sir."
                    if ok else f"Failed to remove \"{target_str}\" from Notepad, sir."
                ),
            }
        return security_gateway.execute_guarded(
            "notepad_delete",
            {"target_text": target_str, "spec": f"text '{target_str[:40]}'"},
            _do_del_text,
            source="intent_dispatcher",
        )

    def _perform_in_app_search(self, app_hint: str, query: str) -> Dict[str, Any]:
        """Opens/focuses a Windows desktop app, locates/focuses its search bar, and searches for `query`."""
        import pyautogui as _pag, pyperclip as _clip, time as _t

        q_clean = (query or "").strip()
        if not q_clean:
            return {
                "handled": True,
                "action": "in_app_search",
                "success": False,
                "speech_response": "What would you like me to search for inside the app, sir?",
            }

        hint = (app_hint or "").strip()
        hint_low = hint.lower()
        target_win = None
        app_display = hint or "the active application"

        if not hint or hint_low in {"it", "this", "this app", "the app", "current app", "opened app", "that app"}:
            # Find top visible non-JARVIS / non-overlay application window
            for w in window_manager.list_windows():
                tlow = (w.title or "").lower()
                plow = (w.process_name or "").lower()
                if w.rect.get("width", 0) < 200 or not w.title.strip():
                    continue
                if any(skip in tlow or skip in plow for skip in ("jarvis", "progman", "program manager", "windows input")):
                    continue
                target_win = w
                app_display = w.title.split(" - ")[-1].strip() or w.process_name.replace(".exe", "")
                break
        else:
            # First check already-running windows
            for w in window_manager.list_windows():
                tlow = (w.title or "").lower()
                plow = (w.process_name or "").lower().replace(".exe", "")
                if (hint_low in tlow or hint_low in plow) and w.rect.get("width", 0) > 150:
                    target_win = w
                    app_display = hint.title() if hint.islower() else hint
                    break

            if not target_win:
                found_apps = app_registry.find_app(hint)
                if not found_apps:
                    return {
                        "handled": True,
                        "action": "in_app_search",
                        "success": False,
                        "speech_response": f"I could not find an installed application named '{hint}', sir.",
                    }
                app_obj = found_apps[0]
                app_display = app_obj.name
                launch_res = app_registry.launch(app_obj.id)
                if not launch_res.get("success"):
                    return {
                        "handled": True,
                        "action": "in_app_search",
                        "success": False,
                        "speech_response": f"I could not open {app_display} to search inside it, sir.",
                    }
                _t.sleep(1.2)
                for w in window_manager.list_windows():
                    tlow = (w.title or "").lower()
                    plow = (w.process_name or "").lower().replace(".exe", "")
                    if (
                        app_obj.name.lower() in tlow
                        or app_obj.id.replace("_", "") in plow
                        or hint_low in tlow
                        or hint_low in plow
                    ) and w.rect.get("width", 0) > 150:
                        target_win = w
                        break

        if not target_win:
            return {
                "handled": True,
                "action": "in_app_search",
                "success": False,
                "speech_response": f"I could not find an active window for {app_display} to search in, sir.",
            }

        window_manager.focus_window(target_win.hwnd)
        _t.sleep(0.35)

        focused_via_uia = False
        try:
            from pywinauto import Desktop
            uw = Desktop(backend="uia").window(handle=target_win.hwnd)
            for idx, d in enumerate(uw.descendants()):
                if idx > 220:
                    break
                try:
                    ft = d.friendly_class_name()
                    if ft not in ("Edit", "ComboBox"):
                        continue
                    nm = (d.window_text() or "").lower()
                    aid = ""
                    try:
                        aid = (d.automation_id() or "").lower()
                    except Exception:
                        pass
                    if any(k in nm or k in aid for k in ("search", "find", "filter", "type here", "query")):
                        r = d.rectangle()
                        if r.width() > 40 and r.height() > 10:
                            d.click_input()
                            _t.sleep(0.2)
                            focused_via_uia = True
                            break
                except Exception:
                    continue
        except Exception as e:
            logger.debug(f"UIA search box scan skipped: {e}")

        if not focused_via_uia:
            plow = (target_win.process_name or "").lower()
            tlow = (target_win.title or "").lower()
            if "spotify" in plow or "spotify" in tlow:
                _pag.hotkey("ctrl", "k")
            elif "code" in plow or "visual studio code" in tlow:
                _pag.hotkey("ctrl", "shift", "f")
            elif any(x in plow or x in tlow for x in ("explorer", "settings", "systemsettings", "msedge")):
                _pag.hotkey("ctrl", "e")
            else:
                _pag.hotkey("ctrl", "f")
            _t.sleep(0.28)

        _pag.hotkey("ctrl", "a")
        _t.sleep(0.06)
        _clip.copy(q_clean)
        _t.sleep(0.06)
        _pag.hotkey("ctrl", "v")
        _t.sleep(0.18)
        _pag.press("enter")

        return {
            "handled": True,
            "action": "in_app_search",
            "success": True,
            "app": app_display,
            "query": q_clean,
            "speech_response": f"Searching for '{q_clean}' inside {app_display}, sir.",
        }

    def try_dispatch(
        self,
        text: str,
        camera_frame_b64: Optional[str] = None,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Attempts to match natural language desktop/browser automation directives
        under unified fail-closed SecurityGateway enforcement and audit logging.
        """
        try:
            res = self._try_dispatch_inner(text, camera_frame_b64=camera_frame_b64, history=history)
        except Exception as exc:
            logger.error(f"Security/dispatch error (fail-closed): {exc}")
            try:
                audit_logger.log_event(
                    SecurityEventType.GATEWAY_ERROR,
                    source="intent_dispatcher",
                    action="dispatch",
                    status="blocked",
                    content_preview=strip_credentials(str(exc)),
                    action_taken="fail_closed_block",
                )
            except Exception:
                pass
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": "Action blocked due to a security dispatch error, sir.",
            }

        if isinstance(res, dict) and res.get("handled"):
            act = str(res.get("action") or "dispatch")
            if act not in ("security_blocked", "approval_required", "emergency_stop", "reset_emergency_stop"):
                try:
                    audit_logger.log_event(
                        SecurityEventType.TOOL_EXECUTED,
                        source="intent_dispatcher",
                        action=act,
                        status="success" if res.get("success", True) else "failed",
                        content_preview=strip_credentials(res.get("speech_response", ""))[:200],
                        action_taken="dispatched",
                    )
                except Exception:
                    pass
        return res

    def _try_dispatch_inner(
        self,
        text: str,
        camera_frame_b64: Optional[str] = None,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> Optional[Dict[str, Any]]:
        raw_t = text.strip()
        raw_tl = raw_t.lower()

        # Clean conversational prefixes for normalization
        t = normalize_directive(raw_t)
        tl = t.lower()

        # 0. Emergency Stop Protocols
        if any(w in raw_tl for w in ["reset emergency stop", "clear emergency stop", "resume automations", "resume systems"]):
            security_gateway.reset_emergency_stop(source="intent_dispatcher")
            return {
                "handled": True,
                "action": "reset_emergency_stop",
                "speech_response": "Emergency stop has been reset, sir. Systems are standing by for directives."
            }

        if any(w in raw_tl for w in ["emergency stop", "halt all", "stop everything", "abort all"]):
            res = security_gateway.emergency_stop(source="intent_dispatcher")
            pending_action_manager.clear()
            try:
                browser_manager.close()
            except Exception:
                pass
            return {
                "handled": True,
                "action": "emergency_stop",
                "result": res,
                "speech_response": "Emergency stop protocol engaged, sir. All desktop and browser automations have been halted immediately."
            }

        # Enforce Emergency Stop on ALL subsequent intent routes (fail closed)
        if security_gateway.is_emergency_stopped():
            audit_logger.log_event(
                SecurityEventType.TOOL_BLOCKED,
                source="intent_dispatcher",
                action="dispatch",
                status="blocked",
                content_preview="Blocked directive while Emergency Stop is active",
                action_taken="emergency_stop_block",
            )
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": "Blocked: Emergency Stop is active. Say 'reset emergency stop' to resume, sir.",
            }

        # Global dangerous shell/pattern fail-closed check before executing any intent
        pre_check = security_gateway.check_action("ui_automation", {"text": text}, source="intent_dispatcher")
        if pre_check.blocked:
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": pre_check.reason,
            }

        # 0b. Phase 7 MCP Servers, Discovered Tools & Dynamic Skills Inspection / Execution
        if any(
            kw in tl
            for kw in (
                "list mcp",
                "show mcp",
                "connected mcp",
                "mcp servers",
                "mcp tools",
                "mcp status",
            )
        ):
            from ..phase7.mcp_client import mcp_manager
            from ..phase7.mcp_registry import mcp_registry

            servers = mcp_manager.list_servers()
            tools = mcp_registry.list_tools()
            srv_names = [f"{s['name']} ({'connected' if s['connected'] else 'offline'})" for s in servers]
            tool_names = [f"{t.server_name}.{t.tool_name}" for t in tools[:15]]
            summary = (
                f"MCP servers: {', '.join(srv_names) if srv_names else 'none configured'}. "
                f"Active dynamic MCP tools ({len(tools)}): {', '.join(tool_names) if tool_names else 'none'}."
            )
            return {"handled": True, "action": "mcp_status", "success": True, "speech_response": f"{summary}, sir."}

        if any(
            kw in tl
            for kw in (
                "list skills",
                "show skills",
                "available skills",
                "what skills",
                "jarvis skills",
            )
        ):
            from ..phase7.skills import skill_manager

            skills = skill_manager.list_skills()
            names = [f"{s['name']} [{s['trust_tier']}]" for s in skills[:12]]
            return {
                "handled": True,
                "action": "skill_list",
                "success": True,
                "skills": skills,
                "speech_response": (
                    f"Loaded {len(skills)} reusable skill(s): {', '.join(names)}, sir."
                    if skills
                    else "No reusable skills are currently loaded, sir."
                ),
            }

        m_skill = re.match(
            r"^(?:run|use|apply|execute)\s+(?:the\s+)?skill\s+['\"]?([a-zA-Z0-9_\-]+)['\"]?(?:\s+(?:on|for|with)\s+(.+))?$",
            tl,
        )
        if m_skill:
            from ..phase7.skills import skill_manager

            sk_name = m_skill.group(1).strip()
            task_arg = (m_skill.group(2) or "").strip()
            s_res = skill_manager.run_skill(
                sk_name,
                {"task": task_arg or raw_t},
                source="intent_dispatcher",
            )
            return {
                "handled": True,
                "action": "skill_execute",
                **s_res,
                "speech_response": s_res.get("speech_response") or s_res.get("error") or f"Executed skill '{sk_name}', sir.",
            }

        # 0b. Real Windows Lock Screen (no shutdown — strictly LockWorkStation)
        if (
            not re.search(r"\b(?:caps|num|scroll|smart|folder|file|notepad|whatsapp|chrome|scroll)\s+lock\b", tl)
            and not re.search(r"\b(?:shutdown|shut\s+down|restart|reboot|power\s+off|turn\s+off|sleep|hibernate)\b", tl)
            and re.search(
                r"^(?:lock\s+(?:the\s+|my\s+|this\s+)?(?:laptop|screen|pc|computer|system|workstation|windows|desktop|machine)"
                r"|lock\s+screen(?:\s+now)?"
                r"|(?:put|switch)\s+(?:the\s+|my\s+)?(?:laptop|pc|system|computer|screen)\s+(?:to|on)\s+lock\s*screen)$",
                tl.rstrip(" .?!,"),
                re.IGNORECASE,
            )
        ):
            return self.lock_windows_screen()

        # 1. WhatsApp Automation: Open/Close, Open [Person]'s Chat, Type in Open Chat & Send, Contact Messaging
        # 1a. Close WhatsApp cleanly
        if re.search(r"^(?:close|exit|quit|terminate)\s+(?:the\s+)?whatsapp(?:\s+(?:app|application|desktop|window))?$", tl, re.IGNORECASE):
            return whatsapp_automation.close_whatsapp()

        # 1a-0. Clear / erase already-typed draft message in WhatsApp
        if "notepad" not in tl and (
            re.search(
                r"^(?:(?:clear|remove|delete|erase|wipe|empty)\s+(?:all\s+)?(?:the\s+)?(?:typed|draft)\s+(?:text|message|messages)"
                r"|(?:clear|remove|delete|erase)\s+(?:what\s+i\s+(?:just\s+)?typed|this\s+message|the\s+message\s+i\s+typed)(?:\s+(?:in|on)\s+whatsapp)?"
                r"|(?:clear|empty|wipe)\s+(?:the\s+)?whatsapp\s+(?:input|box|message|draft|text))$",
                tl, re.IGNORECASE,
            )
            or (
                "whatsapp" in tl
                and re.search(r"\b(?:clear|remove|delete|erase|empty|wipe)\b", tl)
                and re.search(r"\b(?:typed|draft|input|box|message|text)\b", tl)
                and not re.search(r"\b(?:chat|history|everyone|all\s+chats)\b", tl)
            )
        ):
            return whatsapp_automation.clear_typed_message()

        # 1a-0b. WhatsApp Voice / Video Call (supports any natural phrasing dynamically)
        _stop_callees = {
            "me", "it", "that", "this", "back", "off", "help", "support",
            "911", "112", "police", "ambulance", "fire", "him", "her", "them", "us", "someone", "a", "the",
        }
        wa_call_m = (
            re.search(
                r"^(?:please\s+|jarvis\s+)?(?:(?:make|start|place|do|initiate)\s+(?:a\s+|an\s+)?)?"
                r"(?:whatsapp\s+)?(video|voice|audio)?\s*(?:call|ring|dial)\s+(?:to\s+|with\s+|up\s+)?(.+?)(?:\s+(?:on|via|in|using)\s+whatsapp)?$",
                t, re.IGNORECASE,
            )
            or re.search(
                r"^(?:please\s+|jarvis\s+)?give\s+(.+?)\s+(?:a\s+|an\s+)?(?:whatsapp\s+)?(video|voice|audio)?\s*call(?:\s+(?:on|via|in)\s+whatsapp)?$",
                t, re.IGNORECASE,
            )
        )
        if wa_call_m:
            # Determine group order depending on which pattern matched
            g1, g2 = wa_call_m.group(1), wa_call_m.group(2)
            if t.lower().startswith("give "):
                raw_callee, _call_kind_raw = g1, g2
            else:
                _call_kind_raw, raw_callee = g1, g2

            c_mode = (_call_kind_raw or "voice").lower()
            if c_mode == "audio":
                c_mode = "voice"
            callee = re.sub(
                r"\s+(?:on|via|in|using)\s+whatsapp$", "", raw_callee or "", flags=re.IGNORECASE
            )
            callee = re.sub(r"^(?:my|the)\s+", "", callee, flags=re.IGNORECASE).strip(" .?!\"'")
            if callee and callee.lower() not in _stop_callees and (
                "whatsapp" in tl
                or _call_kind_raw is not None
                or 1 <= len(callee.split()) <= 3
            ):
                act_name = "whatsapp_video_call" if c_mode == "video" else "whatsapp_call"
                return security_gateway.execute_guarded(
                    act_name,
                    {"contact": callee, "call_type": c_mode},
                    lambda c=callee, m=c_mode: whatsapp_automation.place_call(contact=c, call_type=m),
                    source="intent_dispatcher",
                )

        # 1a-2. WhatsApp Read Contact Messages / Read Unread Message
        if not re.search(r"\b(?:email|emails|mail|gmail|inbox|file|document|pdf|notes?)\b", tl):
            t_wa = t.rstrip(" .?!,")
            read_wa_m = re.search(
                r"^(?:what\s+(?:messages?\s+)?did\s+(.+?)\s+send(?:\s+(?:me|on\s+whatsapp|to\s+me))?"
                r"|open\s+(.+?)['’]s\s+chat\s+and\s+read(?:\s+(?:it|them|messages?|what\s+(?:they|he|she)\s+sent))?"
                r"|(?:open\s+and\s+)?read\s+(?:the\s+|my\s+)?(?:unread\s+|new\s+|latest\s+)?(?:whatsapp\s+)?messages?(?:\s+(?:from|by)\s+(.+?))?"
                r"|read\s+([a-zA-Z0-9\s\.\+\-]+?)['’]s\s+(?:whatsapp\s+)?(?:messages?|chat|text)"
                r"|open\s+(?:the\s+)?unread\s+(?:whatsapp\s+)?(?:chat|message)s?)$",
                t_wa, re.IGNORECASE,
            )
            if read_wa_m:
                cand = (
                    read_wa_m.group(1)
                    or read_wa_m.group(2)
                    or read_wa_m.group(3)
                    or read_wa_m.group(4)
                    or ""
                ).strip(" ,.!?")
                cand = re.sub(r"\b(?:on|in|whatsapp|please|sir|jarvis)\b", "", cand, flags=re.IGNORECASE).strip()
                if cand.lower() in {"the", "unread", "new", "latest", "it", "them", "this", "that", "my"}:
                    cand = ""
                return whatsapp_automation.read_messages_from_contact(cand)

            # 1a-3. Check Unread WhatsApp Messages
            if re.search(
                r"\b(?:unread|new)\s+(?:whatsapp\s+)?messages?\b"
                r"|\bcheck\s+(?:my\s+)?whatsapp(?:\s+messages?)?\b"
                r"|\bdid\s+i\s+(?:get|receive)\s+any\s+(?:new\s+|unread\s+)?(?:whatsapp\s+)?messages?\b"
                r"|\bany\s+(?:new|unread)\s+(?:whatsapp\s+)?messages?\b"
                r"|\bhow\s+many\s+unread\s+(?:whatsapp\s+)?messages?\b",
                tl, re.IGNORECASE,
            ):
                return whatsapp_automation.check_unread_messages()

            # 1a-4. Follow-up: Who sent them / From whom
            if re.search(
                r"^(?:who\s+sent\s+(?:them|it|those|these|the\s+(?:unread\s+)?messages?|that)|from\s+whom\b|who\s+(?:texted|messaged)\s+me\b)",
                tl, re.IGNORECASE,
            ):
                return whatsapp_automation.get_unread_senders()

        # 1b. Open [Person]'s chat / chat with [Person] directly
        open_chat_m = re.search(
            r"^(?:open|start|go\s+to|switch\s+to)\s+(?:the\s+)?(?:chat\s+with\s+)?([a-zA-Z0-9\s\.\+\-]+?)(?:['’]s\s+chat|\s+chat)(?:\s+(?:on|in)\s+whatsapp)?$",
            t, re.IGNORECASE
        )
        if not open_chat_m:
            open_chat_m = re.search(
                r"^(?:open|start)\s+(?:whatsapp\s+)?chat\s+(?:with\s+)([a-zA-Z0-9\s\.\+\-]+)$",
                t, re.IGNORECASE
            )
        if open_chat_m:
            chat_target = re.sub(r"\b(on|in|whatsapp|please|sir|jarvis)\b", "", open_chat_m.group(1), flags=re.IGNORECASE).strip(" ,.!?")
            if chat_target and chat_target.lower() not in {"whatsapp", "my", "the", "a"}:
                contact_display = chat_target.title() if chat_target.islower() else chat_target
                opened, wa_win = whatsapp_automation.ensure_whatsapp_open(timeout_sec=8.0)
                if not opened or not wa_win:
                    return {
                        "handled": True,
                        "action": "open_whatsapp",
                        "success": False,
                        "speech_response": "I could not open WhatsApp, sir. Please check that it is installed."
                    }
                chat_ok = whatsapp_automation._search_and_open_contact(wa_win, contact_display)
                if not chat_ok:
                    pending_action_manager.create_whatsapp_contact_pending()
                    return {
                        "handled": True,
                        "action": "whatsapp_contact_not_found",
                        "contact": contact_display,
                        "speech_response": f"Sir, that contact '{contact_display}' is not in your WhatsApp. Which person should I search for?"
                    }
                pending_action_manager.create_whatsapp_message_pending(contact_display)
                return {
                    "handled": True,
                    "action": "whatsapp_contact_opened",
                    "contact": contact_display,
                    "speech_response": f"I have opened {contact_display}'s chat. What message would you like to send, sir?"
                }

        # 1c. Type [message] and send it (for already-open WhatsApp chat!)
        # Matches: "Type Hi, how are you? I am coming today to college and send it"
        send_open_m = re.search(
            r"^(?:(?:please\s+)?(?:type|write|send|dictate|say)\s+)?(.+?)[,;\s]+(?:and\s+)?send(?:\s+(?:it|this|the\s+message|now))?[.!?]*$",
            t, re.IGNORECASE
        )
        if send_open_m and not re.search(r"\b(?:to\s+[A-Z][a-z]+|on\s+notepad|in\s+notepad)\b", t) and not re.match(r"^(?:what|who|did|when|where|why|how|which)\b", tl):
            clean_msg = send_open_m.group(1).strip()
            # Ensure we strip any leading "type " if regex skipped optional group or nested
            clean_msg = re.sub(r"^(?:please\s+)?(?:type|write|dictate|say|send)\s+(?:this\s+|that\s+|the\s+message\s+)?", "", clean_msg, flags=re.IGNORECASE).strip()
            if clean_msg and len(clean_msg) >= 1:
                logger.info(f"Routing to WhatsApp open-chat type+send via SecurityGateway: {clean_msg!r}")
                pending_action_manager.clear()
                return security_gateway.execute_guarded(
                    "whatsapp_send",
                    {"contact": "current_chat", "message": clean_msg},
                    lambda m=clean_msg: whatsapp_automation.type_message_in_open_chat(m, send_immediately=True),
                    source="intent_dispatcher",
                )

        # 1d. One-shot Contact Messaging: "send a message to Anna saying Hi", "type hi to Anna"
        wa_contact = None
        wa_message = None

        m_delim = re.search(
            r"^(?:send\s+(?:a\s+)?(?:whatsapp\s+)?(?:message\s+)?to|message|text|type\s+to|write\s+to|whatsapp|tell)\s+([a-zA-Z0-9\+\s]+?)(?:\s+saying|\s+with\s+text|\s+that|:)\s+(.+)$",
            t, re.IGNORECASE
        )
        if m_delim:
            wa_contact = m_delim.group(1).strip()
            wa_message = m_delim.group(2).strip()

        if not wa_contact:
            m_wa = re.search(r"^(?:send\s+(?:a\s+)?)?whatsapp(?:\s+message)?\s+(?:to\s+)?([a-zA-Z0-9\+\s]+?)\s+(?:saying\s+|that\s+|:\s+)?(.+)$", t, re.IGNORECASE)
            if m_wa:
                wa_contact = m_wa.group(1).strip()
                wa_message = m_wa.group(2).strip()

        # Direct "type/send/write/text [msg] to [contact]" — guarded so sentences like
        # "Type Hi, how was the day? ... to you" do NOT match as a WhatsApp contact named "you"!
        if not wa_contact:
            m_direct = re.search(r"^(?:type|send|write|text)\s+([a-zA-Z0-9\s\.\!,\?'-]+?)\s+to\s+([a-zA-Z0-9\+\s]+)$", t, re.IGNORECASE)
            if m_direct:
                candidate_msg = m_direct.group(1).strip()
                candidate_contact = m_direct.group(2).strip()
                cand_c_lower = candidate_contact.lower()
                non_contact_targets = {
                    "you", "me", "him", "her", "it", "us", "them", "everyone", "someone",
                    "notepad", "chrome", "college", "school", "office", "work", "home",
                    "this", "that", "here", "there"
                }
                has_question_in_msg = "?" in candidate_msg
                if (
                    cand_c_lower not in non_contact_targets
                    and len(candidate_contact.split()) <= 3
                    and not (has_question_in_msg and "whatsapp" not in tl)
                    and not any(f in candidate_msg.lower() for f in ["message", "whatsapp", "text", "send it"])
                ):
                    wa_message = candidate_msg
                    wa_contact = candidate_contact

        if wa_contact and wa_message:
            wa_contact = re.sub(r"\b(on whatsapp|in whatsapp|please|jarvis|sir)\b", "", wa_contact, flags=re.IGNORECASE).strip()
            wa_message = re.sub(r"\b(please|jarvis|sir)\b", "", wa_message, flags=re.IGNORECASE).strip()
            if wa_contact and wa_message:
                logger.info(f"Routing to WhatsApp automation: contact='{wa_contact}', message='{wa_message}'")
                prep_res = whatsapp_automation.prepare_message(wa_contact, wa_message)
                if prep_res.get("success"):
                    pending_action_manager.create_whatsapp_pending_action(wa_contact, wa_message)
                return prep_res

        # 2. Windows Calculator Automation vs Universal Mathematical Engine
        # 2a. Real Windows Calculator Automation:
        # Matches: "calculate 250 multiplied by 45 in calculator", "in calculator do 250 * 45",
        # "open calculator and calculate 1500 / 30", "use calculator to calculate the square root of 144"
        is_windows_calc_directive = (
            "calculator" in tl
            and any(op in tl for op in [
                "calculate", "compute", "solve", "into", "times", "multiplied", "divided",
                "plus", "minus", "%", "percent", "+", "-", "*", "/", "power", "sqrt", "square root"
            ])
        )
        if is_windows_calc_directive:
            logger.info(f"Routing to genuine Windows Calculator: '{text}'")
            calc_res = calculator_automation.calculate(text)
            if calc_res.get("success"):
                return {
                    "handled": True,
                    "action": "calculator_compute",
                    "result": calc_res,
                    "speech_response": calc_res["speech_response"]
                }
            else:
                return {
                    "handled": True,
                    "action": "calculator_compute",
                    "error": calc_res.get("error"),
                    "speech_response": calc_res.get("speech_response", f"I attempted to perform the calculation in Windows Calculator, but encountered an error: {calc_res.get('error')}")
                }

        # Clear Calculator
        if any(p in tl for p in ["clear calculator", "reset calculator", "clear calc"]):
            res = calculator_automation.clear()
            return {
                "handled": True,
                "action": "calculator_clear",
                "speech_response": res.get("speech_response", "Calculator has been cleared, sir.")
            }

        # 2b. Universal Mathematical Engine (zero LLM latency, deterministic evaluation)
        # Never hijack brightness, volume, duration/seek, or email commands containing numbers/%
        _math_excluded = any(
            w in tl for w in [
                "brightness", "brighten", "dim", "volume", "speaker", "speakers", "audio",
                "sound", "mute", "unmute", "forward", "rewind", "backward", "second", "seconds",
                "minute", "minutes", "email", "mail", "gmail", "line", "lines",
            ]
        )
        has_math_cues = (not _math_excluded) and any(cue in tl for cue in [
            "plus", "minus", "times", "multiplied", "divided", "over",
            "percent", "%", "power", "squared", "cubed", "square root", "sqrt",
            "+", "-", "*", "/", "^"
        ])
        if has_math_cues:
            parsed_math = math_engine.parse_natural_query(text)
            if parsed_math:
                logger.info(f"Evaluating math expression locally: '{text}' -> '{parsed_math}'")
                math_res = math_engine.calculate(text)
                if math_res.get("success"):
                    return {
                        "handled": True,
                        "action": "math_evaluate",
                        "result": math_res,
                        "speech_response": math_res["speech_response"]
                    }

        # 2c. Exact Windows Master Speaker Volume Control (pycaw Core Audio)
        if re.search(r"\b(?:speaker\s+|system\s+|master\s+|pc\s+|audio\s+)?volume\b", tl) or re.search(
            r"^(?:mute|unmute)(?:\s+(?:the\s+|my\s+)?(?:speakers?|volume|audio|sound|pc|laptop))?$",
            tl, re.IGNORECASE
        ):
            # Preserve explicit YouTube/in-video toggle if user named YouTube/video specifically
            if "youtube" in tl or ("video" in tl and not re.search(r"\d+", tl)):
                if "mute" in tl and "unmute" not in tl:
                    ok_ym = youtube_music_manager.send_youtube_shortcut("m")
                    return {
                        "handled": True,
                        "action": "youtube_mute",
                        "success": ok_ym,
                        "speech_response": "YouTube muted, sir." if ok_ym else "Could not find an active YouTube window, sir.",
                    }
                if any(k in tl for k in ("up", "increase", "raise", "louder")):
                    return youtube_music_manager.volume_up()
                if any(k in tl for k in ("down", "decrease", "lower", "quieter")):
                    return youtube_music_manager.volume_down()
            else:
                from .volume_control import volume_controller

                if re.search(r"\bunmute\b", tl):
                    return volume_controller.set_mute(False)
                if re.search(r"\bmute\b", tl):
                    return volume_controller.set_mute(True)
                if re.search(r"^(?:what(?:'s|\s+is)|check|get|tell\s+me)\s+(?:the\s+|my\s+)?(?:current\s+)?(?:speaker\s+|system\s+|master\s+)?volume\b", tl):
                    cur_v = volume_controller.get_volume()
                    muted_v = volume_controller.is_muted()
                    if cur_v is None:
                        return {
                            "handled": True,
                            "action": "get_volume",
                            "success": False,
                            "speech_response": "I could not read the current Windows speaker volume, sir.",
                        }
                    m_txt = " (currently muted)" if muted_v else ""
                    return {
                        "handled": True,
                        "action": "get_volume",
                        "success": True,
                        "level": cur_v,
                        "speech_response": f"Your speaker volume is currently at {cur_v} percent{m_txt}, sir.",
                    }

                # Relative step explicitly specified with "by <N>" (e.g. "increase volume by 20%")
                by_v_m = re.search(r"\bby\s+(-?\d+(?:\.\d+)?)\s*(?:%|percent)?\b", tl)
                to_v_m = re.findall(r"(?:\bto|\bat|=)\s*(-?\d+(?:\.\d+)?)\s*(?:%|percent)?\b", tl)
                any_v_m = re.findall(r"(-?\d+(?:\.\d+)?)\s*(?:%|percent)\b", tl)
                is_v_up = bool(re.search(r"\b(?:increase|raise|turn\s+up|boost|louder|volume\s+up|higher)\b", tl))
                is_v_down = bool(re.search(r"\b(?:decrease|lower|reduce|turn\s+down|quieter|volume\s+down)\b", tl))

                if to_v_m and not by_v_m:
                    tgt = int(round(float(to_v_m[-1])))
                    return volume_controller.set_volume(tgt)
                if by_v_m and (is_v_up or is_v_down):
                    step = int(round(float(by_v_m.group(1))))
                    return volume_controller.adjust_volume(-step if is_v_down else step)
                if any_v_m and not (is_v_up or is_v_down):
                    return volume_controller.set_volume(int(round(float(any_v_m[-1]))))
                # Handle bare "volume 60" / "set volume 60"
                bare_v_m = re.search(r"\bvolume\s+(?:level\s+)?(-?\d+)\b", tl)
                if bare_v_m and not by_v_m and not (is_v_up or is_v_down):
                    return volume_controller.set_volume(int(bare_v_m.group(1)))
                if is_v_up or is_v_down:
                    return volume_controller.adjust_volume(-10 if is_v_down else 10)

        # 3. YouTube Music Playback & Media Controls
        # 3a. Media Controls — verified UIA + Core Audio playback state transitions
        _pause_patterns = [
            "pause the song", "pause music", "pause playback", "pause song",
            "pause the video", "pause video", "pause the music", "pause youtube", "pause it",
        ]
        if (any(w in tl for w in _pause_patterns) or re.match(r"^pause(?:\s+now|\s+please)?$", tl)) and not any(
            x in tl for x in ["open", "launch", "play", "resume"]
        ):
            return youtube_music_manager.pause()

        _resume_patterns = [
            "resume the song", "resume music", "resume playback", "resume song",
            "resume the video", "resume video", "play the video", "play the song",
            "play the music", "resume youtube", "unpause",
        ]
        _has_resume = any(w in tl for w in _resume_patterns) or (
            "resume" in tl and not re.search(r"\bresume\b.*\b(?:file|my\s+\w+\s+file|job|work)\b", tl)
            and not re.search(r"\bfind\b|\bopen\b|\bsearch\b", tl)
        )
        if _has_resume and not re.search(r"^(?:play|listen)\s+(?!the\s+(?:song|video|music)\b)\S", tl):
            return youtube_music_manager.resume()

        if any(w in tl for w in ["next song", "next track", "skip song", "skip track", "next video"]):
            return youtube_music_manager.next_track()

        # Check explicit YouTube Skip Ad (including typos like 'skip the add' / 'skip advertisement') & Dynamic Seek BEFORE bare "go back"
        if re.search(
            r"\bskip\s+(?:the\s+|this\s+|youtube\s+)?(?:ads?|adds?|advertisements?|commercials?)\b",
            tl,
        ):
            return youtube_music_manager.skip_ad()

        _has_duration = bool(re.search(
            r"(?:\d+|half\s+a\s+minute|quarter\s+minute|one\s+min|two\s+min|thirty\s+sec|twenty\s+sec|fifteen\s+sec|ten\s+sec|minute|minutes|mins?|seconds?|secs?)",
            tl,
        ))
        fwd_m = re.search(
            r"\b(?:skip\s+forward|move\s+forward|go\s+forward|fast\s+forward|seek\s+forward|forward|ahead)\b",
            tl,
        ) or re.search(r"\bskip\s+(?:\d+|one|two|three|five|ten|fifteen|twenty|thirty|forty|fifty)\s*(?:seconds?|secs?|minutes?|mins?)", tl)
        if fwd_m and not re.search(r"\bnote\b", tl):
            secs = self._parse_duration_seconds(tl, default_seconds=10)
            return youtube_music_manager.seek(secs)

        bwd_m = re.search(
            r"\b(?:rewind|backward|seek\s+back(?:ward)?|skip\s+back(?:ward)?|move\s+back(?:ward)?|go\s+backward)\b"
            r"|\b(?:go\s+)?back\b.*?(?:\d+|minute|minutes|mins?|seconds?|secs?|half\s+a\s+minute)",
            tl,
        )
        if bwd_m:
            secs = self._parse_duration_seconds(tl, default_seconds=10)
            return youtube_music_manager.seek(-secs)

        if any(w in tl for w in ["previous song", "prev song", "previous track", "previous video", "go back"]):
            return youtube_music_manager.prev_track()

        if any(w in tl for w in ["stop the music", "stop music", "stop song", "stop the song"]):
            return youtube_music_manager.stop()

        # 3b. Song Playback Request: "Play Believer", "Play Kesariya on youtube", "Listen to Starboy", "Play Shape of You by Ed Sheeran"
        play_match = re.search(r"^(?:play|listen\s+to|search\s+and\s+play)\s+(?:the\s+song\s+|song\s+)?(.+)", tl, re.IGNORECASE)
        if play_match and not any(w in tl for w in ["game", "calculator", "notepad", "chrome", "edge"]):
            raw_song = play_match.group(1).strip()
            raw_song = re.sub(r"\s+(?:on|in)\s+youtube\b", "", raw_song, flags=re.IGNORECASE).strip()

            # Extract inline profile if provided
            chrome_profiles = [p.to_dict() for p in browser_manager.get_profiles("chrome")]
            matched_prof, cleaned_song = extract_chrome_profile(raw_song, chrome_profiles)
            inline_profile_query = matched_prof.get("name") if matched_prof else None
            song_query = cleaned_song.strip() if cleaned_song.strip() else raw_song

            # If no inline profile but active profile exists, use it
            if not inline_profile_query and browser_manager._selected_profile:
                inline_profile_query = browser_manager._selected_profile.name

            logger.info(f"Dispatching YouTube song playback: '{song_query}', profile='{inline_profile_query}'")
            return youtube_music_manager.play_song(song_query, inline_profile_query)

        # 4. Show Running Applications / Windows
        if any(p in tl for p in ["show running", "running applications", "running apps", "running windows", "active windows", "list open applications", "list windows"]):
            wins = window_manager.list_windows()
            if not wins:
                return {
                    "handled": True,
                    "action": "list_windows",
                    "speech_response": "There are currently no active top-level user windows detected on the desktop, sir."
                }
            win_names = [f"• {w.title} ({w.process_name})" for w in wins[:10]]
            speech = f"I have detected {len(wins)} active application windows, sir:\n" + "\n".join(win_names)
            return {
                "handled": True,
                "action": "list_windows",
                "windows": [w.to_dict() for w in wins],
                "speech_response": speech
            }

        # 5. Screen Capture / Screenshot
        if any(p in tl for p in ["take a screenshot", "capture screen", "screenshot"]):
            target = None
            for w in window_manager.list_windows():
                if w.title.lower() in tl or w.process_name.lower().replace(".exe", "") in tl:
                    target = w.title
                    break
            snap = screenshot_service.capture(target_window=target)
            if snap.get("success"):
                speech = f"Screenshot of {snap['target']} has been captured successfully, sir ({snap['width']}x{snap['height']})."
                return {
                    "handled": True,
                    "action": "screenshot",
                    "result": snap,
                    "speech_response": speech
                }

        # 5c. In-App Search ("open <app> and search for <query>", "search <query> in <app>", "search inside it for <query>")
        open_and_search_m = re.search(
            r"^(?:open|launch|start)\s+(.+?)\s+and\s+search(?:\s+for)?\s+(.+)$",
            tl, re.IGNORECASE,
        )
        if open_and_search_m:
            _app_q = re.sub(r"\b(?:the|app|application|desktop)\b", "", open_and_search_m.group(1), flags=re.IGNORECASE).strip()
            _s_query = open_and_search_m.group(2).strip()
            _s_query = re.sub(r"\b(?:inside\s+it|in\s+it|there)\b", "", _s_query, flags=re.IGNORECASE).strip()
            if _app_q and _app_q not in {"chrome", "google", "youtube", "gmail", "browser", "web", "notepad", "whatsapp"}:
                return self._perform_in_app_search(_app_q, _s_query)

        in_app_search_m = (
            re.search(
                r"^search\s+(?:inside|within)\s+(.+?)\s+(?:for\s+)?(.+)$",
                tl, re.IGNORECASE,
            )
            or re.search(
                r"^search(?:\s+for)?\s+(.+?)\s+(?:in|inside)\s+(?:the\s+)?(.+?)(?:\s+app|\s+application)?$",
                tl, re.IGNORECASE,
            )
            or re.search(
                r"^in\s+(?:the\s+)?(.+?)(?:\s+app|\s+application)?\s+search(?:\s+for)?\s+(.+)$",
                tl, re.IGNORECASE,
            )
        )
        if in_app_search_m:
            g1, g2 = in_app_search_m.group(1).strip(), in_app_search_m.group(2).strip()
            # Distinguish "search inside <app> for <query>" vs "search <query> in <app>"
            if tl.startswith("search inside") or tl.startswith("search within") or tl.startswith("in "):
                _app_q, _s_query = g1, g2
            else:
                _s_query, _app_q = g1, g2
            _app_clean = re.sub(r"\b(?:the|app|application)\b", "", _app_q, flags=re.IGNORECASE).strip()
            _skip_in_app = {"google", "chrome", "youtube", "web", "the web", "edge", "notes", "my notes", "files", "my files", "folder", "folders", "notepad"}
            if _app_clean.lower() not in _skip_in_app:
                return self._perform_in_app_search(_app_clean, _s_query)

        # 6. Search the Web
        search_match = re.search(r"(?:search(?:\s+(?:the\s+web|google|for))?\s+)(.+)", tl, re.IGNORECASE)
        if search_match and not any(w in tl for w in ["open", "launch", "close", "start"]):
            query = search_match.group(1).strip()
            query = re.sub(r"\b(on google|in chrome|on edge)\b", "", query).strip()
            if len(query) > 1:
                res = browser_manager.search_web(query)
                results_text = ""
                if res.get("top_results"):
                    results_text = " Top results include: " + "; ".join(res["top_results"][:3]) + "."
                speech = f"I have executed a search for '{query}', sir.{results_text}"
                return {
                    "handled": True,
                    "action": "browser_search",
                    "result": res,
                    "speech_response": speech
                }

        # 6b-FOLLOWUP. Context-aware Notepad Follow-ups ("in notepad", "write that in notepad", "put it in notepad")
        if re.search(
            r"^(?:(?:open\s+notepad\s+and\s+)?(?:(?:write|type|put|paste|copy|add|save|send)\s+)?"
            r"(?:that|this|it|the\s+(?:above|last|previous)\s*(?:code|answer|text|output|response)?|the\s+code)\s+"
            r"(?:in|into|to|on)\s+notepad"
            r"|(?:in|into|to|on)\s+notepad(?:\s+(?:please|now))?)$",
            t, re.IGNORECASE,
        ):
            prev_content = self._extract_previous_content_from_history(history)
            if prev_content:
                return self._write_raw_to_notepad(prev_content, "the previous content")
            # If user only said "in notepad" without anything prior, open Notepad honestly or ask what to write
            return {
                "handled": True,
                "action": "notepad_write",
                "success": False,
                "speech_response": "I did not find any previously generated code or text to write into Notepad, sir. Please tell me what to write.",
            }

        # 6b. Write / Type text in Notepad (AI code/content generation via Gemini, plus direct verbatim dictation)
        # Case-preserving matches on `t` with re.DOTALL so multiline code snippets are preserved cleanly:
        notepad_write_m = re.search(
            r"(?:(?:open\s+notepad\s+and\s+)?(?:write|type|put|paste|enter|add|code|generate|create)\s+(.+?)\s+(?:in|into|to|on)\s+notepad"
            r"|(?:in|into)\s+notepad\s+(?:write|type|put|paste|enter|add|code|generate|create)\s+(.+)"
            r"|(?:open\s+notepad\s+and\s+(?:write|type|paste|code|generate|create)\s+(.+)))",
            t, re.IGNORECASE | re.DOTALL
        )

        # Bare dictation ("Type Hi, how was the day? ..." or "Dictate ...") — NOT WhatsApp ("send it" or "to <contact>" or "on whatsapp")
        dictate_m = None
        if not notepad_write_m and not re.search(r"\b(?:on\s+whatsapp|in\s+whatsapp)\b", tl):
            dictate_m = re.search(
                r"^(?:type(?:\s+this|\s+verbatim|\s+exactly)?|dictate)\s*:?\s+(.+)$",
                t, re.IGNORECASE | re.DOTALL
            )

        if notepad_write_m or dictate_m:
            if notepad_write_m:
                text_to_write = (notepad_write_m.group(1) or notepad_write_m.group(2) or notepad_write_m.group(3) or "").strip()
                allow_ai_gen = True
            else:
                text_to_write = (dictate_m.group(1) or "").strip()
                # Bare "Type <sentence>" is direct verbatim dictation unless user explicitly says "type code/program ..."
                allow_ai_gen = bool(re.search(
                    r"\b(?:code\s+in|program\s+(?:in|for)|full\s+code|algorithm\s+for|bst\s+(?:code|in))\b",
                    text_to_write.lower()
                ))

            # If pronoun target ("this", "that", "it", "the code"), pull directly from conversation history
            if text_to_write.lower() in {"that", "this", "it", "the code", "above", "above code", "previous code", "previous answer"}:
                prev_content = self._extract_previous_content_from_history(history)
                if prev_content:
                    return self._write_raw_to_notepad(prev_content, "the previous content")

            # If multiline / code already provided verbatim, inject directly without re-generating
            if text_to_write and ("\n" in text_to_write or any(tok in text_to_write for tok in ("#include", "def ", "class ", "<html>"))):
                return self._write_raw_to_notepad(text_to_write, "the provided content")

            if text_to_write:
                import time as _nt, pyperclip as _np_clip
                import pyautogui as _np_pag
                import win32gui as _w32gui, win32con as _w32con

                # ── Generate complete code / content via Gemini (primary) with Groq fallback ──
                is_code_or_qa = allow_ai_gen and any(kw in text_to_write.lower() for kw in [
                    "code", "program", "function", "bst", "binary search tree", "avl", "tree",
                    "algorithm", "sort", "search", "explain", "write a", "linked list", "graph",
                    "fibonacci", "factorial", "example", "question", "answer", "essay",
                    "paragraph", "note about", "in c", "in python", "in java", "in cpp", "in c++",
                    "c language", "python language", "java language", "using c", "using python",
                    "using java", "binary search", "bubble sort", "merge sort", "quick sort",
                    "stack", "queue", "hash", "heap", "recursion", "dynamic programming",
                    "data structure", "oop", "class", "object", "inheritance", "full code",
                ])
                content_to_type = text_to_write
                ai_generated_ok = False
                if is_code_or_qa:
                    from ..services.ai_failover import ai_failover as _ai_failover_nb
                    gen_prompt = (
                        f"The user asked JARVIS to write this in Notepad: '{text_to_write}'.\n"
                        "Provide the complete, clean, ready-to-run source code or plain-text answer. "
                        "Do NOT include markdown code fences (```), commentary before/after, or explanations unless requested. "
                        "Output ONLY the raw clean text/code for Notepad."
                    )
                    nb_res = _ai_failover_nb.generate_sync(
                        gen_prompt,
                        system_instruction=(
                            "You are a precise code and plain-text generator for Notepad. "
                            "Output raw ready-to-run content without markdown fences or chatter."
                        ),
                        max_tokens=2500,
                        temperature=0.2,
                        strip_fences=True,
                    )
                    raw_gen = (nb_res.get("text") or "").strip()
                    if nb_res.get("success") and len(raw_gen) > 15:
                        content_to_type = raw_gen
                        ai_generated_ok = True
                        logger.info(
                            f"[NOTEPAD] Generated code/content via {nb_res.get('provider')} "
                            f"(failover={nb_res.get('failed_over')}, {len(raw_gen)} chars)"
                        )

                # ── Find real VISIBLE Notepad window or launch Win11 Notepad ──
                np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
                if not np_win:
                    app_registry.launch("notepad")
                    for _ in range(10):
                        _nt.sleep(0.4)
                        np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
                        if np_win:
                            break

                if np_win:
                    if np_win.is_minimized:
                        window_manager.restore_window(np_win.hwnd)
                        _nt.sleep(0.25)
                    window_manager.focus_window(np_win.hwnd)
                    window_manager.record_opened(kind="app", name="Notepad", hwnd=np_win.hwnd, process_name=np_win.process_name)
                    _nt.sleep(0.35)
                    np_win, edit_hwnd, cx, cy = self._find_notepad_window_and_editor()
                    if not np_win:
                        return {
                            "handled": True,
                            "action": "notepad_write",
                            "success": False,
                            "speech_response": "Notepad window disappeared while focusing, sir.",
                        }

                    injected_ok, pasted_len = self._inject_notepad_buffer(
                        np_win, edit_hwnd, cx, cy, content_to_type, replace_all=False
                    )
                    logger.info(
                        f"[NOTEPAD] Injected {len(content_to_type)} chars (ok={injected_ok}, wm_len={pasted_len}) at ({cx},{cy})."
                    )
                    if not injected_ok or pasted_len == 0:
                        return {
                            "handled": True,
                            "action": "notepad_write",
                            "success": False,
                            "speech_response": "I opened Notepad, sir, but Windows prevented typing into the editor area."
                        }

                    return {
                        "handled": True,
                        "action": "notepad_write",
                        "success": True,
                        "speech_response": (
                            f"I have generated and written the complete code for '{text_to_write}' into Notepad, sir."
                            if is_code_or_qa and ai_generated_ok
                            else "I have written the exact text into Notepad, sir."
                        )
                    }
                else:
                    return {
                        "handled": True,
                        "action": "notepad_write",
                        "success": False,
                        "speech_response": "I could not open a visible Notepad window to write the text, sir."
                    }

        # 6c. Save Notepad file
        notepad_save_m = re.search(
            r"save\s+(?:this\s+)?(?:notepad\s+)?(?:file|document|note)(?:\s+as\s+(.+))?",
            tl, re.IGNORECASE
        )
        if notepad_save_m:
            save_name = (notepad_save_m.group(1) or "").strip()
            import pyautogui as _sav_pag, time as _sav_t, pyperclip as _sav_clip
            active_wins = window_manager.list_windows()
            np_win = next(
                (w for w in active_wins if "notepad" in w.process_name.lower() or "notepad" in w.title.lower()),
                None
            )
            if np_win:
                def _do_notepad_save():
                    window_manager.focus_window(np_win.hwnd)
                    _sav_t.sleep(0.3)
                    if save_name:
                        _sav_pag.hotkey("ctrl", "shift", "s")   # Save As
                        _sav_t.sleep(1.0)
                        _sav_clip.copy(save_name)
                        _sav_pag.hotkey("ctrl", "v")
                        _sav_t.sleep(0.3)
                        _sav_pag.press("enter")
                        _sav_t.sleep(0.5)
                        return {"handled": True, "action": "notepad_save",
                                "speech_response": f"Saving the file as '{save_name}', sir."}
                    _sav_pag.hotkey("ctrl", "s")   # Save
                    _sav_t.sleep(0.5)
                    return {"handled": True, "action": "notepad_save",
                            "speech_response": "File saved, sir."}
                return security_gateway.execute_guarded(
                    "notepad_save",
                    {"filename": save_name or "active_document"},
                    _do_notepad_save,
                    source="intent_dispatcher",
                )
            return {"handled": True, "action": "notepad_save", "success": False,
                    "speech_response": "Notepad is not open, sir. Please open it first."}

        # 6d. Notepad Delete / Remove Text & Line-Range Removal
        np_del_res = self._handle_notepad_delete(t, tl)
        if np_del_res is not None:
            return np_del_res

        # 6e. Notepad Cursor Next Line ("move cursor to next line", "next line in notepad and write ...")
        nl_m = re.search(
            r"^(?:please\s+|jarvis\s+)?(?:(?:move|put|take|set|bring)\s+(?:the\s+)?(?:notepad\s+)?cursor\s+(?:to|on)\s+(?:the\s+)?|"
            r"(?:go|jump|move|step|skip|drop|start)\s+(?:to\s+|down\s+(?:to\s+)?)?(?:the\s+|a\s+)?)?"
            r"(?:next|new)\s+line(?:\s+(?:in|on)\s+notepad)?"
            r"(?:\s*(?:,?\s*(?:and\s+)?(?:write|type|add|append|put|insert)\s+(.+?))|(?:\s+(?:in|on)\s+notepad))?$",
            t, re.IGNORECASE,
        )
        if nl_m and (
            "notepad" in tl
            or re.search(r"\bcursor\b", tl)
            or self._find_notepad_window_and_editor()[0] is not None
        ):
            opt_txt = re.sub(r"\s+(?:in|on)\s+notepad$", "", (nl_m.group(1) or ""), flags=re.IGNORECASE).strip()
            return self._move_notepad_next_line(opt_txt)

        # 6f. Real Windows Screen Brightness Control (verified via WMI / DDC-CI readback)
        if "brightness" in tl or re.search(r"\b(?:dim|brighten|brighter)\s+(?:the\s+|my\s+)?(?:screen|display|monitor)\b", tl):
            if re.search(r"^(?:what(?:'s|\s+is)|check|get|tell\s+me)\s+(?:the\s+|my\s+)?(?:current\s+)?(?:screen\s+|display\s+|monitor\s+)?brightness\b", tl):
                cur_b = brightness_controller.get_brightness()
                if cur_b is None:
                    return {
                        "handled": True,
                        "action": "get_brightness",
                        "success": False,
                        "speech_response": "I could not read the current monitor brightness level, sir.",
                    }
                return {
                    "handled": True,
                    "action": "get_brightness",
                    "success": True,
                    "level": cur_b,
                    "speech_response": f"Your screen brightness is currently at {cur_b} percent, sir.",
                }

            by_b_m = re.search(r"\bby\s+(-?\d+(?:\.\d+)?)\s*(?:%|percent)?\b", tl)
            to_b_m = re.findall(r"(?:\bto|\bat|=)\s*(-?\d+(?:\.\d+)?)\s*(?:%|percent)?\b", tl)
            any_pct_m = re.findall(r"(-?\d+(?:\.\d+)?)\s*(?:%|percent)\b", tl)
            is_b_up = bool(re.search(r"\b(?:increase|raise|turn\s+up|boost|brighten|brighter|higher)\b", tl))
            is_b_down = bool(re.search(r"\b(?:decrease|lower|reduce|turn\s+down|dim|darker)\b", tl))

            if to_b_m and not by_b_m:
                return brightness_controller.set_brightness(int(round(float(to_b_m[-1]))))
            if by_b_m and (is_b_up or is_b_down):
                step = int(round(float(by_b_m.group(1))))
                return brightness_controller.adjust_brightness(-step if is_b_down else step)
            if any_pct_m and not (is_b_up or is_b_down):
                return brightness_controller.set_brightness(int(round(float(any_pct_m[-1]))))
            bare_b_m = re.search(r"\b(?:brightness|level)\s+(-?\d+)\b", tl)
            if bare_b_m and not by_b_m and not (is_b_up or is_b_down):
                return brightness_controller.set_brightness(int(bare_b_m.group(1)))
            if is_b_up or is_b_down:
                return brightness_controller.adjust_brightness(-20 if is_b_down else 20)

        # 6c. Image Generation (checked before open/launch to avoid conflict)
        # Matches: "generate an image of a sunset", "create a picture of a dragon", "draw a cat"
        img_m = re.search(
            r"(?:generate|create|draw|make|produce)\s+(?:an?\s+)?(?:image|picture|photo|illustration|painting|artwork)\s+(?:of\s+|showing\s+|depicting\s+)?(.+)",
            tl, re.IGNORECASE
        )
        if img_m and image_generation_service:
            img_prompt = img_m.group(1).strip()
            img_res = image_generation_service.generate(img_prompt)
            return {
                "handled": True,
                "action": "image_generation",
                "success": img_res.get("success", False),
                "path": img_res.get("path"),
                "speech_response": img_res.get("speech_response", "Image generation complete, sir.")
            }

        # 7. Open / Launch [Browser, Website, Chrome Profile, Application]
        # Guard: Do NOT hijack local files/folders/emails ("open my resume file", "open notes.txt", "open Zomato email")
        _is_file_or_email_open = bool(
            (
                re.search(
                    r"(?:\b(?:file|folder|document|email|mail|inbox)\b|\.(?:txt|pdf|docx|doc|xlsx|xls|py|js|ts|cpp|c|java|md|json|png|jpg)\b)",
                    tl,
                )
                or re.match(r"^(?:open|launch|show|go\s+to)\s+(?:my\s+|the\s+)?gmail$", tl)
            )
            and not re.search(r"\b(?:file\s+explorer|explorer|chrome|gmail\.com)\b", tl)
        )
        open_match = None if _is_file_or_email_open else re.search(r"^(?:open|launch|start|run)\s+(.+)", tl, re.IGNORECASE)
        if open_match:
            raw_target = open_match.group(1).strip()

            # ── 7-PRE. FORCE-DESKTOP GUARD ───────────────────────────────────
            # Some apps (WhatsApp, Telegram, Copilot, Store, etc.) must ALWAYS
            # launch as their Windows desktop application, never as a website.
            # This guard runs BEFORE the Chrome/website checks below.
            rt_lower = raw_target.lower().strip()
            # Strip common noise words to get the app name
            rt_clean = re.sub(r"\b(the|app|application|desktop|please|jarvis)\b", "", rt_lower).strip()
            if rt_clean in FORCE_DESKTOP_APPS or any(re.match(rf"^{re.escape(x)}\b", rt_clean) for x in FORCE_DESKTOP_APPS):
                # WhatsApp gets its own dedicated handler
                if rt_clean in ("whatsapp", "wa", "whatsapp desktop", "whatsapp messenger", "whatsapp app"):
                    return whatsapp_automation.open_whatsapp()
                # All others: launch via app registry
                found = app_registry.find_app(rt_clean)
                if found:
                    launch_res = app_registry.launch(found[0].id)
                    name = found[0].name
                    return {
                        "handled": True,
                        "action": "launch_app",
                        "result": launch_res,
                        "speech_response": (
                            f"{name} is now open, sir."
                            if launch_res.get("success")
                            else f"I could not open {name} on your system, sir. Please ensure it is installed."
                        )
                    }

            # Check Chrome profiles dynamically
            chrome_profiles = [p.to_dict() for p in browser_manager.get_profiles("chrome")]
            matched_profile, cleaned_after_profile = extract_chrome_profile(raw_target, chrome_profiles)
            inline_profile_query = matched_profile.get("name") if matched_profile else None
            cleaned_target = re.sub(r"\b(please|application|app|browser|website|site|jarvis|account|profile)\b", "", cleaned_after_profile).strip()

            # 7a. Check if target is a web URL, common website, or domain
            target_key = cleaned_target.lower().strip()
            # Do NOT route known desktop-only apps to the website handler
            is_force_desktop = (target_key in FORCE_DESKTOP_APPS
                                or any(target_key.startswith(x) for x in FORCE_DESKTOP_APPS))
            is_common_site = (not is_force_desktop) and (target_key in COMMON_WEBSITES)
            has_domain = any(dom in target_key for dom in [".com", ".org", ".net", ".io", ".edu", ".in", ".co", ".ai", ".tv", "http://", "https://"])
            is_explicit_site = any(cue in raw_target.lower() for cue in ["website", "site", ".com", "http", "www."])
            is_url_target = is_common_site or has_domain or is_explicit_site

            if is_url_target:
                if is_common_site:
                    url = COMMON_WEBSITES[target_key]
                elif target_key.startswith("http://") or target_key.startswith("https://"):
                    url = target_key
                elif target_key.startswith("www."):
                    url = f"https://{target_key}"
                else:
                    clean_domain = target_key.replace(" ", "")
                    if "." not in clean_domain:
                        clean_domain += ".com"
                    url = f"https://www.{clean_domain}"

                ssrf_err = check_ssrf(url)
                if ssrf_err:
                    audit_logger.log_event(
                        SecurityEventType.SSRF_BLOCKED,
                        source="intent_dispatcher",
                        action="browser_open",
                        status="blocked",
                        content_preview=ssrf_err,
                        action_taken="ssrf_block",
                        metadata={"url": url},
                    )
                    return {
                        "handled": True,
                        "action": "security_blocked",
                        "blocked": True,
                        "success": False,
                        "speech_response": f"Blocked unsafe URL navigation: {ssrf_err}",
                    }

                # ── SAME-WINDOW TAB LOGIC ────────────────────────────────────
                # If Chrome is already open AND user has not explicitly requested a different profile,
                # open the site in a new tab in the SAME window instead of launching a new window.
                # Only use a new window when user explicitly asks for a different profile.
                active_wins = window_manager.list_windows()
                existing_chrome = next((w for w in active_wins if "chrome" in w.process_name.lower()), None)
                user_requested_different_profile = matched_profile is not None and (
                    browser_manager._selected_profile is None or
                    matched_profile.get("folder") != browser_manager._selected_profile.folder
                )

                if existing_chrome and not user_requested_different_profile:
                    import pyautogui as _np_pag, time as _np_t, pyperclip as _np_clip
                    window_manager.focus_window(existing_chrome.hwnd)
                    _np_t.sleep(0.3)
                    _np_pag.hotkey("ctrl", "t")     # open new tab
                    _np_t.sleep(0.4)
                    _np_clip.copy(url)
                    _np_pag.hotkey("ctrl", "l")     # focus address bar
                    _np_t.sleep(0.15)
                    _np_pag.hotkey("ctrl", "v")     # paste URL
                    _np_t.sleep(0.1)
                    _np_pag.press("enter")
                    _np_t.sleep(0.3)
                    site_label = target_key.title()
                    return {
                        "handled": True,
                        "action": "browser_new_tab",
                        "url": url,
                        "speech_response": f"Opening {site_label} in a new tab, sir."
                    }

                # No Chrome open (or explicit different profile) → launch new window
                if not matched_profile and chrome_profiles:
                    # Prefer the already-active profile if one exists
                    if browser_manager._selected_profile:
                        active = browser_manager._selected_profile
                        matched_profile = next(
                            (p for p in chrome_profiles if p.get("folder") == active.folder),
                            None
                        )
                    if not matched_profile:
                        pref = (settings.PREFERRED_CHROME_PROFILE or "").strip().lower()
                        matched_profile = (
                            next((p for p in chrome_profiles if pref and (pref in p.get("name", "").lower() or pref in p.get("email", "").lower())), None)
                            if pref else None
                        ) or next((p for p in chrome_profiles if p.get("is_default")), chrome_profiles[0])

                task_dict = {"browser": "chrome", "url": url}
                res = pending_action_manager.execute_with_profile(matched_profile or {}, task_dict)
                site_label = target_key.title()
                return {
                    "handled": True,
                    "action": "browser_open",
                    "result": res,
                    "speech_response": res.get("speech_response", f"Opening {site_label} in Google Chrome, sir.")
                }

            # 7b. Check if target is Chrome browser specifically
            if "chrome" in raw_target.lower() or matched_profile is not None:
                if matched_profile:
                    task_dict = {"browser": "chrome", "url": None}
                    res = pending_action_manager.execute_with_profile(matched_profile, task_dict)
                    speech = f"Google Chrome is now open with {matched_profile.get('name', 'selected')}'s profile, sir."
                    return {
                        "handled": True,
                        "action": "browser_open",
                        "result": res,
                        "speech_response": speech
                    }

                # Check if Chrome is already open (only if no specific profile was requested)
                active_wins = window_manager.list_windows()
                chrome_win = next((w for w in active_wins if "chrome" in w.process_name.lower()), None)
                if chrome_win and "another window" not in tl:
                    focus_res = window_manager.focus_window(chrome_win.hwnd)
                    return {
                        "handled": True,
                        "action": "focus_window",
                        "speech_response": "Google Chrome is already open. I have brought its window to the foreground, sir."
                    }

                if len(chrome_profiles) > 1 and not inline_profile_query:
                    pending_data = pending_action_manager.create_browser_pending_action(
                        browser="chrome", url=None, raw_target="Google Chrome"
                    )
                    return {
                        "handled": True,
                        "action": "browser_open",
                        "status": "AWAITING_PROFILE_SELECTION",
                        "browser": pending_data["browser"],
                        "profiles": pending_data["profiles"],
                        "url": None,
                        "speech_response": pending_data["speech_response"]
                    }
                else:
                    target_p = matched_profile or (chrome_profiles[0] if chrome_profiles else {})
                    task_dict = {"browser": "chrome", "url": None}
                    res = pending_action_manager.execute_with_profile(target_p, task_dict)
                    return {
                        "handled": True,
                        "action": "browser_open",
                        "result": res,
                        "speech_response": res.get("speech_response", "Google Chrome is now open, sir.")
                    }

            # 7c. Check universal installed application registry (WhatsApp, Calculator, VS Code, Notepad, Excel, Word, etc.)
            #
            # IMPORTANT: WhatsApp and other chat/messaging apps must launch their DESKTOP application,
            # NOT be treated as a website and opened in Chrome.  We check the registry first, and
            # only fall back to a browser URL if no desktop app is found AND the target genuinely
            # looks like a web destination.
            lookup_target = cleaned_target if cleaned_target else raw_target

            # --- Explicit desktop-app guard for well-known messaging/communication apps ---
            DESKTOP_PRIORITY_APPS = {
                "whatsapp": "whatsapp",
                "wa": "whatsapp",
                "telegram": "telegram",
                "tg": "telegram",
                "discord": "discord",
                "teams": "microsoft_teams",
                "microsoft teams": "microsoft_teams",
                "zoom": "zoom",
                "skype": "skype",
            }
            lt_lower = lookup_target.lower().strip()
            for key, hint_id in DESKTOP_PRIORITY_APPS.items():
                if key == lt_lower or lt_lower.startswith(key):
                    # Only WhatsApp has a special open_whatsapp handler
                    if key in ("whatsapp", "wa"):
                        return whatsapp_automation.open_whatsapp()
                    # For others try app registry
                    found = app_registry.find_app(lookup_target)
                    if found:
                        target_app = found[0]
                        launch_res = app_registry.launch(target_app.id)
                        speech = (
                            f"{target_app.name} is now open, sir."
                            if launch_res.get("success")
                            else f"I could not open {target_app.name}, sir."
                        )
                        return {"handled": True, "action": "launch_app", "result": launch_res, "speech_response": speech}

            found_apps = app_registry.find_app(lookup_target)
            if found_apps:
                target_app = found_apps[0]
                if target_app.running and "another window" not in tl:
                    focus_res = window_manager.focus_window(target_app.name)
                    if focus_res.get("success"):
                        return {
                            "handled": True,
                            "action": "focus_window",
                            "speech_response": f"{target_app.name} is already running. I have brought its window to the foreground, sir."
                        }

                launch_res = app_registry.launch(target_app.id)
                if launch_res.get("success") and launch_res.get("verified"):
                    speech = f"Successfully launched {target_app.name}, sir. Window is active on desktop."
                    return {
                        "handled": True,
                        "action": "launch_app",
                        "result": launch_res,
                        "speech_response": speech
                    }
                else:
                    return {
                        "handled": True,
                        "action": "launch_app",
                        "error": launch_res.get("error", "Window failed to appear"),
                        "speech_response": f"I attempted to launch {target_app.name}, but the application window failed to open within the timeout period, sir."
                    }
            elif len(lookup_target) >= 2 and not any(w in lookup_target.lower() for w in ["window", "screen", "telemetry", "menu"]):
                # Only fall through to browser if the target is NOT a known messaging/desktop app
                # and the user did NOT explicitly ask for a desktop application
                _requested_desktop_app = bool(re.search(r"\b(?:app|application|desktop|software|program)\b", raw_target.lower()))
                if lt_lower in [k for k in DESKTOP_PRIORITY_APPS] or _requested_desktop_app:
                    return {
                        "handled": True,
                        "action": "launch_app",
                        "success": False,
                        "speech_response": f"I could not find {lookup_target} installed on your system, sir."
                    }
                # Open unknown target as a website in Chrome (SSRF checked first)
                clean_site = lookup_target.lower().strip().replace(" ", "")
                if "." not in clean_site:
                    clean_site += ".com"
                url = f"https://www.{clean_site}"
                ssrf_err = check_ssrf(url)
                if ssrf_err:
                    return {
                        "handled": True,
                        "action": "security_blocked",
                        "blocked": True,
                        "success": False,
                        "speech_response": f"Blocked unsafe URL navigation: {ssrf_err}",
                    }
                default_p = chrome_profiles[0] if chrome_profiles else {}
                task_dict = {"browser": "chrome", "url": url}
                res = pending_action_manager.execute_with_profile(default_p, task_dict)
                return {
                    "handled": True,
                    "action": "browser_open",
                    "result": res,
                    "speech_response": f"Opening {lookup_target} online in Google Chrome, sir."
                }

        # 8. Close / Exit / Quit [ANY Opened Application, Window, or File]
        close_match = re.search(
            r"^(?:close|exit|terminate|quit|shut\s+down|kill)\s+(.+)$",
            tl, re.IGNORECASE,
        )
        if close_match:
            raw_target = close_match.group(1).strip(" .?!\"'")
            target = raw_target
            # Keep contextual pronouns intact ("the file", "the app", "it", "that"); otherwise strip filler nouns
            if target.lower() not in {"it", "this", "that", "last", "last one", "last opened", "the file", "that file", "this file", "file", "the app", "that app", "this app", "app", "the application", "that application", "the window", "the folder"}:
                target = re.sub(r"\b(?:application|app|window|document|please|jarvis|sir)\b", "", target, flags=re.IGNORECASE).strip()
                target = re.sub(r"\s+", " ", target).strip()
            close_res = window_manager.close_target(target or raw_target)
            if close_res.get("success"):
                return {
                    "handled": True,
                    "action": "close_window",
                    "success": True,
                    "result": close_res,
                    "speech_response": close_res.get("message", f"I have closed {close_res.get('closed_name', raw_target)}, sir."),
                }
            return {
                "handled": True,
                "action": "close_window",
                "success": False,
                "speech_response": close_res.get(
                    "message",
                    f"Could not find an active window or file matching '{raw_target}' to close, sir.",
                ),
            }

        # 9. Minimize / Maximize / Restore / Switch
        if "minimize" in tl:
            match = re.search(r"minimize\s+(.+)", tl)
            if match:
                tgt = match.group(1).strip()
                res = window_manager.minimize_window(tgt)
                return {
                    "handled": True,
                    "action": "minimize_window",
                    "speech_response": f"Minimized {tgt}, sir." if res.get("success") else f"Could not find an active window for {tgt} to minimize."
                }

        if "maximize" in tl:
            match = re.search(r"maximize\s+(.+)", tl)
            if match:
                tgt = match.group(1).strip()
                res = window_manager.maximize_window(tgt)
                return {
                    "handled": True,
                    "action": "maximize_window",
                    "speech_response": f"Maximized {tgt}, sir." if res.get("success") else f"Could not find an active window for {tgt} to maximize."
                }

        # 9b. Weather & Current Time
        try:
            from .weather_service import weather_service as _ws
        except Exception:
            _ws = None

        if _ws:
            # Current time intent: "what time is it", "what is the current time", "time in London"
            time_m = re.search(
                r"\b(?:current\s+)?time\b.*?(?:in\s+(.+)|$)",
                tl, re.IGNORECASE
            )
            is_time_query = bool(re.search(
                r"\b(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:current\s+)?time|what\s+time\s+is\s+it|current\s+time|time\s+now|tell\s+me\s+the\s+time)\b",
                tl, re.IGNORECASE
            ))
            if is_time_query:
                tz_loc = time_m.group(1).strip() if time_m and time_m.group(1) else None
                res = _ws.get_current_time(tz_loc)
                return {"handled": True, "action": "current_time", **res}

            # Weather intent: "what is the weather in Hyderabad", "weather in my village", "temperature in Chennai"
            weather_m = re.search(
                r"\b(?:weather|temperature|forecast|climate|how\s+(?:hot|cold|warm))\b.*?\b(?:in|at|for|of)\b\s+(.+)",
                tl, re.IGNORECASE
            )
            if weather_m:
                city = weather_m.group(1).strip()
                # Clean trailing noise words
                city = re.sub(r"\b(?:today|now|currently|please|sir|jarvis)\b", "", city, flags=re.IGNORECASE).strip()
                if len(city) >= 2:
                    res = _ws.get_weather(city)
                    return {"handled": True, "action": "weather", **res}

            # Also match bare "weather" without preposition — default to configured city
            if re.search(r"^(?:weather|temperature|forecast)$", tl.strip(), re.IGNORECASE):
                res = _ws.get_weather(settings.DEFAULT_WEATHER_CITY)
                return {"handled": True, "action": "weather", **res}

        # 10. Phase 4: Long-Term Memory, File Intelligence, Personal Assistant, Screen Context
        if phase4_intent_handler:
            try:
                p4_res = phase4_intent_handler.try_dispatch(t, tl, raw_t)
                if p4_res:
                    return p4_res
            except Exception as e:
                logger.error(f"Phase 4 intent dispatch error: {e}")

        # 11. Gmail Integration
        # "open gmail", "check my emails", "are there any important mails for me",
        # "can you read silexa ai mail", "read the Zomato mail", "read the first email",
        # "open the Flipkart email", "read email from Amazon"
        if gmail_service:
            _has_email_word = bool(re.search(r"\b(?:emails?|mails?|gmail|inbox)\b", tl))

            if _has_email_word:
                tl_em = tl.rstrip(" .?!,")
                if re.search(r"\b(?:reconnect|reauthorize|re-?auth|refresh|sign\s+in|connect|fix|login)\b.*\b(?:gmail|email|mail)\b|\b(?:gmail|email|mail)\b.*\b(?:reconnect|reauthorize|re-?auth|refresh|sign\s+in|login)\b", tl_em, re.IGNORECASE):
                    res = gmail_service.reauthorize()
                    return {"handled": True, "action": "gmail_reauth", **res}

                # 11-DIRECT. Fast direct Gmail thread ID URI handling (/inbox/<thread_id>)
                tid_m = re.search(r"\b(?:thread(?:\s+id)?|email\s+id|inbox/)\s*([a-fA-F0-9]{12,32})\b", tl_em, re.IGNORECASE)
                if tid_m:
                    res = gmail_service.open_thread_direct(tid_m.group(1))
                    return {"handled": True, "action": "gmail_thread_direct", **res}

                # 11a. Bare "open gmail" / "open my email" / "open inbox" (without sender filter)
                if re.match(
                    r"^(?:open|launch|show|go\s+to)\s+(?:my\s+|the\s+)?(?:gmail|email|mail|inbox)(?:\s+inbox)?$",
                    tl_em, re.IGNORECASE,
                ):
                    res = gmail_service.open_inbox()
                    return {"handled": True, "action": "gmail_open", **res}

                # 11b. Specific Email Read / Open (by multi-word sender, subject, ordinal, or 'this'/'latest')
                _ordinal_email_pat = (
                    r"\b(?:first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|"
                    r"sixth|6th|seventh|7th|eighth|8th|ninth|9th|tenth|10th|"
                    r"(?:email|mail)\s*(?:number|#|no\.?)?\s*\d{1,2})\b"
                )
                _has_ordinal = bool(re.search(_ordinal_email_pat, tl_em, re.IGNORECASE))
                _is_plural_list = bool(
                    re.search(r"\b(?:emails|mails)\b", tl_em)
                    and not _has_ordinal
                    and not re.search(r"\b(?:from|about|by)\s+[a-z0-9@._-]+\b", tl_em)
                )
                _is_generic_list = bool(
                    re.search(
                        r"^(?:check|show|get|fetch|list|read|are\s+there|do\s+i\s+have)\s+"
                        r"(?:my\s+|any\s+|the\s+)?(?:new|unread|latest|recent|important|all)?\s*(?:emails|mails|inbox|gmail)$"
                        r"|\b(?:any|important|new|unread)\s+(?:emails|mails)\s+(?:for\s+me|received|today)\b",
                        tl_em, re.IGNORECASE,
                    )
                )

                _wants_specific_email = (not _is_plural_list and not _is_generic_list) and bool(
                    _has_ordinal
                    or re.search(
                        r"\b(?:open|read|show|summarize|explain)\b.*\b(?:from|about|by|this|that|it|latest|last|current)\b"
                        r"|\b(?:open|read|show|summarize|check)\s+(?:and\s+(?:open|read|show)\s+)?(?:the\s+|that\s+)?(?!important\b|new\b|unread\b|recent\b|latest\b|my\b)[a-z0-9@._-]+(?:\s+[a-z0-9@._-]+){0,4}\s+(?:email|mail)\b"
                        r"|\b(?:open|read|show)\s+(?:and\s+(?:open|read|show)\s+)?(?:the\s+|that\s+)?(?:latest|last)\s+(?:email|mail)\b"
                        r"|\bwhat\s+(?:did|does)\s+.+?\s+(?:email|mail)\s+(?:say|mean|contain)\b"
                        r"|\btell\s+me\s+(?:about|what(?:'s|\s+is)\s+in)\s+(?:the\s+|that\s+)?.+?\s+(?:email|mail)\b",
                        tl_em, re.IGNORECASE,
                    )
                )

                if _wants_specific_email:
                    q_work = re.sub(
                        r"^(?:(?:please|kindly)\s+)?(?:(?:open|launch)\s+and\s+(?:read|show)|(?:read|show)\s+and\s+open|"
                        r"tell\s+me\s+(?:about|what(?:'s|\s+is)\s+in)|what\s+(?:did|does)|open|read|show|check|summarize|explain)\s+",
                        "", tl_em, flags=re.IGNORECASE,
                    ).strip()
                    q_stripped = re.sub(
                        r"\b(?:the|my|a|an|this|that|it|email|mail|emails|mails|gmail|message|"
                        r"from|about|by|regarding|say|says|mean|contain|please|sir|jarvis|one)\b",
                        " ", q_work, flags=re.IGNORECASE,
                    )
                    q_stripped = re.sub(r"\s+", " ", q_stripped).strip()
                    if not q_stripped:
                        q_stripped = "this" if re.search(r"\b(?:this|that|it|current)\b", tl_em) else "latest"

                    res = gmail_service.read_email(q_stripped)
                    # Open direct #inbox/<thread_id> in Chrome only when user explicitly asked to open/show it
                    if (
                        res.get("success")
                        and re.search(r"\b(?:open|launch|show)\b", tl_em)
                        and ("threadId" in res or "id" in res)
                    ):
                        tid = res.get("threadId") or res.get("id")
                        gmail_service.open_email_in_chrome(tid, sender=res.get("from", ""))
                    return {"handled": True, "action": "gmail_read", **res}

                # 11c. List unread / new / recent / important emails
                _has_check_verb = bool(re.search(
                    r"\b(?:check|show|get|fetch|read|list|any|new|unread|important|recent|what|do\s+i\s+have|received|are\s+there)\b", tl
                ))
                if _has_check_verb:
                    res = gmail_service.get_unread_emails()
                    return {"handled": True, "action": "gmail_list", **res}

        # 12. Camera Vision
        # "can you see me", "what am I holding", "what brand is this", "describe my surroundings"
        if camera_vision:
            cam_m = re.search(
                r"(?:\bcan\s+you\s+see\s+me\b"
                r"|\bdo\s+you\s+see\s+me\b"
                r"|\bare\s+you\s+seeing\s+me\b"
                r"|^(?:see\s+me|who\s+am\s+i|am\s+i\s+visible)\b"
                r"|what\s+(?:am\s+i\s+holding|is\s+(?:this|in\s+my\s+hand)|(?:is\s+)?behind\s+me)"
                r"|(?:what|which)\s+(?:brand|company|product|snack|packet|bottle|wrapper|drink|item)(?:\s+name)?\s+(?:is\s+)?(?:this|that|it|in\s+my\s+hand)"
                r"|(?:brand|company)\s+name\b"
                r"|look\s+at\s+(?:this|me|my\s+\w+)"
                r"|identify\s+(?:this|what\s+i\s+have)"
                r"|what\s+(?:do\s+you\s+see|can\s+you\s+see)"
                r"|describe\s+(?:my\s+)?(?:surroundings?|background|room|environment)"
                r"|scan\s+(?:my\s+)?(?:surroundings?|room|area)"
                r"|(?:use|open|check)\s+(?:your\s+|the\s+)?camera\b)",
                tl, re.IGNORECASE
            )
            if cam_m and "screen" not in tl:
                if re.search(r"\b(?:surroundings?|background|behind|room|environment)\b", tl):
                    res = camera_vision.describe_surroundings(raw_t, frontend_frame_b64=camera_frame_b64)
                elif re.search(r"\b(?:holding|hand|this|object|item|brand|product)\b", tl):
                    res = camera_vision.identify_object(raw_t, frontend_frame_b64=camera_frame_b64)
                else:
                    res = camera_vision.answer_visual_question(raw_t, frontend_frame_b64=camera_frame_b64)
                return {"handled": True, "action": "camera_vision", **res}

        # 13. Local File & Folder Search
        # "find my resume", "where is my project folder", "open the Downloads folder", "open notes.txt"
        if file_search_service:
            find_m = re.search(
                r"^(?:(?:please|can\s+you|could\s+you|hey\s+jarvis|jarvis)[,\s]+)*(?:find|search\s+for|locate|where\s+is)\s+(?:my\s+)?(?:file\s+|folder\s+)?(.+?)(?:\s+file|\s+folder)?$",
                tl, re.IGNORECASE
            )
            if find_m and not re.search(r"\b(?:chrome|youtube|whatsapp|app|website)\b", tl):
                query = find_m.group(1).strip()
                if len(query) >= 2:
                    search_type = "folder" if re.search(r"\bfolder\b", tl) else "file" if re.search(r"\bfile\b", tl) else "both"
                    res = file_search_service.find(query, search_type)
                    return {"handled": True, "action": "file_search", **res}

            open_file_m = re.search(
                r"^(?:(?:please|can\s+you|could\s+you|hey\s+jarvis|jarvis)[,\s]+)*open\s+(?:my\s+)?(?:the\s+)?(?:file\s+|folder\s+)?(.+?)(?:\s+file|\s+folder)?$",
                tl, re.IGNORECASE
            )
            if open_file_m and re.search(
                r"(?:\b(?:file|folder|document)\b|\.(?:txt|pdf|docx|doc|xlsx|xls|py|js|ts|cpp|c|java|md|json|png|jpg)\b)",
                tl
            ):
                query = open_file_m.group(1).strip()
                if len(query) >= 2:
                    res = file_search_service.find_and_open(query)
                    return {"handled": True, "action": "file_open", **res}

        return None

    @staticmethod
    def lock_windows_screen() -> Dict[str, Any]:
        """Lock the Windows workstation cleanly via user32.LockWorkStation with rundll32 fallback."""
        import ctypes
        import subprocess

        try:
            ok = bool(ctypes.windll.user32.LockWorkStation())
            if ok:
                logger.info("[SYSTEM] Windows screen locked via user32.LockWorkStation().")
                return {
                    "handled": True,
                    "action": "lock_screen",
                    "success": True,
                    "method": "LockWorkStation",
                    "speech_response": "Screen locked, sir.",
                }
        except Exception as e_api:
            logger.warning(f"user32.LockWorkStation failed ({e_api}); trying rundll32 fallback.")

        try:
            proc = subprocess.run(
                ["rundll32.exe", "user32.dll,LockWorkStation"],
                capture_output=True,
                timeout=4,
            )
            if proc.returncode == 0:
                logger.info("[SYSTEM] Windows screen locked via rundll32 fallback.")
                return {
                    "handled": True,
                    "action": "lock_screen",
                    "success": True,
                    "method": "rundll32",
                    "speech_response": "Screen locked, sir.",
                }
        except Exception as e_sub:
            return {
                "handled": True,
                "action": "lock_screen",
                "success": False,
                "error": str(e_sub),
                "speech_response": f"I could not lock your Windows screen, sir: {e_sub}",
            }

        return {
            "handled": True,
            "action": "lock_screen",
            "success": False,
            "speech_response": "Windows rejected the lock screen request, sir.",
        }

    async def try_ai_dispatch(
        self,
        text: str,
        history: Optional[List[Dict[str, str]]] = None,
        camera_frame_b64: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Tier-2 Iron Man Native Function/Tool Calling Router.
        Translates natural, casual, or imperfect English directives into strictly
        verified Python/Windows/WhatsApp/Notepad/Gmail/Brightness/Vision tool calls
        using Gemini `types.Tool` primary with Groq OpenAI tool-calling failover.
        Returns execution result or None if query is purely conversational.
        """
        # Enforce Emergency Stop BEFORE Tier-2 LLM Tool Calling
        if security_gateway.is_emergency_stopped():
            audit_logger.log_event(
                SecurityEventType.TOOL_BLOCKED,
                source="try_ai_dispatch",
                action="ai_dispatch",
                status="blocked",
                content_preview="Blocked AI tool dispatch while Emergency Stop is active",
                action_taken="emergency_stop_block",
            )
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": "Blocked: Emergency Stop is active. Reset Emergency Stop to resume, sir.",
            }

        action_cues = [
            "open", "launch", "start", "run", "play", "listen", "send", "message",
            "type", "text", "tell", "calculate", "close", "exit", "quit", "minimize",
            "maximize", "screenshot", "search", "youtube", "whatsapp", "calculator",
            "chrome", "account", "profile", "brightness", "bright", "brighten", "dim",
            "dark", "display", "screen", "notepad", "line", "cursor", "clear", "remove",
            "delete", "erase", "wipe", "save", "call", "video", "voice", "ring",
            "email", "mail", "gmail", "inbox", "unread", "read", "see", "look",
            "camera", "webcam", "holding", "desktop", "weather", "temperature", "time",
            "date", "pause", "resume", "next", "previous", "stop", "volume", "mute",
            "find", "locate", "file", "folder", "remember", "memory", "note", "write",
            "code", "tab", "window", "app", "website", "switch", "change", "set",
            "adjust", "increase", "decrease", "lower", "raise", "turn", "make", "hop",
            "drop", "go", "check", "who", "skip", "ad", "add", "ads", "advertisement",
            "lock", "workstation", "mcp", "skill", "tool", "use", "invoke", "compute",
        ]
        tl = (text or "").lower()
        has_dynamic_mcp = False
        try:
            from ..phase7.mcp_registry import mcp_registry
            has_dynamic_mcp = len(mcp_registry.select_relevant_tools(text, max_tools=3)) > 0 and len(tl) >= 8
        except Exception:
            has_dynamic_mcp = False
        if not has_dynamic_mcp and not any(cue in tl for cue in action_cues):
            return None

        try:
            from .jarvis_tools import dispatch_via_llm_tools
            return await dispatch_via_llm_tools(
                text,
                history=history,
                camera_frame_b64=camera_frame_b64,
            )
        except Exception as e:
            logger.warning(f"Tier-2 Iron Man tool dispatch failed: {e}")
            return None

intent_dispatcher = IntentDispatcher()
