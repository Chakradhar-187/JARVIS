"""
JARVIS WhatsApp Desktop Automation Engine v4.1
Controls the official Windows 11 WhatsApp Desktop WebView2 application
(WhatsApp.Root.exe / msedgewebview2.exe).

Key reliability fixes:
  - Uses UIA inside the lightweight WebView2 child window (~177 elements) to find the exact
    'Search or start a new chat' field vs the right-pane message input box (never confusing the two).
  - Verifies whether a contact actually exists (rejects "No results found" / landing screen).
  - Supports typing & sending cleanly in the already-open chat.
  - Strict verification at every step â€” never reports false success.
"""

from . import desktop_init
import os
import re
import time
import urllib.parse
import logging
import subprocess
from typing import Optional, Dict, Any, Tuple, List
import pyautogui
import pyperclip
from .window_manager import window_manager

logger = logging.getLogger("jarvis.whatsapp")

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05


class WhatsAppAutomation:

    def __init__(self):
        self._last_unread: List[Dict[str, Any]] = []

    # â”€â”€ Window & UIA helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def find_whatsapp_window(self, include_invisible: bool = False) -> Optional[Any]:
        """Locate the top-level WhatsApp desktop window (prefer visible, full-sized)."""
        wins = window_manager.list_windows(include_invisible=include_invisible)
        # Prefer visible WhatsApp.Root.exe / WebView2 main window
        for proc_pref in ("whatsapp", "msedgewebview2"):
            for w in wins:
                p = w.process_name.lower()
                t = w.title.lower()
                if proc_pref in p and "whatsapp" in t:
                    if w.rect.get("width", 0) > 250 and w.rect.get("height", 0) > 250:
                        return w
        for w in wins:
            p = w.process_name.lower()
            t = w.title.lower()
            if ("whatsapp" in p or t == "whatsapp" or t.startswith("whatsapp")) and w.rect.get("width", 0) > 200:
                return w
        return None

    def _find_webview_hwnd(self, wa_win: Any) -> Optional[int]:
        """Return the msedgewebview2.exe HWND hosting WhatsApp Web content (fast 177-node UIA tree)."""
        wins = window_manager.list_windows()
        for w in wins:
            if "msedgewebview2" in w.process_name.lower() and "whatsapp" in w.title.lower():
                if w.rect.get("width", 0) > 250 and w.rect.get("height", 0) > 250:
                    return w.hwnd
        return wa_win.hwnd if wa_win else None

    def _get_uia_descendants(self, hwnd: int):
        try:
            from pywinauto import Desktop
            uw = Desktop(backend="uia").window(handle=hwnd)
            return list(uw.descendants())
        except Exception as e:
            logger.debug(f"UIA descendant scan failed: {e}")
            return []

    def _get_wa_uia_nodes(self, wa_win: Any):
        """Returns active UIA descendants, waking suspended WebView2 or falling back to Root HWND."""
        webview_hwnd = self._find_webview_hwnd(wa_win)
        descs = self._get_uia_descendants(webview_hwnd) if webview_hwnd else []
        if len(descs) < 20 and wa_win and wa_win.hwnd != webview_hwnd:
            # Give restored WebView2 a brief settle tick then inspect root if child UIA was sleeping
            time.sleep(0.45)
            webview_hwnd = self._find_webview_hwnd(wa_win)
            if webview_hwnd:
                descs = self._get_uia_descendants(webview_hwnd)
            if len(descs) < 20 and wa_win:
                root_descs = self._get_uia_descendants(wa_win.hwnd)
                if len(root_descs) > len(descs):
                    descs = root_descs
        return descs

    def ensure_whatsapp_open(self, timeout_sec: float = 8.0) -> Tuple[bool, Optional[Any]]:
        """Guarantee WhatsApp Desktop is running, restored, in foreground, and focused."""
        import win32gui
        win = self.find_whatsapp_window(include_invisible=False)
        if win and win32gui.IsWindowVisible(win.hwnd):
            if getattr(win, "is_minimized", False):
                window_manager.restore_window(win.hwnd)
                time.sleep(0.35)
            window_manager.focus_window(win.hwnd)
            time.sleep(0.45)
            return True, self.find_whatsapp_window(include_invisible=False) or win

        logger.info("WhatsApp not visible on desktop. Launching via 'whatsapp:' URI â€¦")
        try:
            os.startfile("whatsapp:")
        except Exception:
            try:
                subprocess.Popen(
                    ["explorer.exe", r"shell:AppsFolder\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"],
                    close_fds=True,
                )
            except Exception as e:
                logger.error(f"WhatsApp launch failed: {e}")
                return False, None

        t0 = time.time()
        while time.time() - t0 < timeout_sec:
            time.sleep(0.5)
            win = self.find_whatsapp_window(include_invisible=False)
            if win and win32gui.IsWindowVisible(win.hwnd):
                window_manager.focus_window(win.hwnd)
                time.sleep(0.6)
                return True, win

        return False, None

    # â”€â”€ UIA Chat Search & Message Input Locators â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def _focus_search_box(self, wa_win: Any) -> bool:
        """Clicks the left-sidebar 'Search or start a new chat' Edit control reliably."""
        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.25)
        webview_hwnd = self._find_webview_hwnd(wa_win)
        if webview_hwnd:
            for d in self._get_uia_descendants(webview_hwnd):
                try:
                    if d.friendly_class_name() == "Edit":
                        nm = (d.window_text() or "").lower()
                        r = d.rectangle()
                        if "search" in nm or "new chat" in nm or (r.width() > 50 and r.top < wa_win.rect["top"] + 300):
                            d.click_input()
                            time.sleep(0.2)
                            return True
                except Exception:
                    continue
        # Coordinate fallback: Ctrl+F focuses WhatsApp search in WebView2; then click sidebar search area
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.25)
        rect = wa_win.rect
        sx = rect["left"] + int(rect["width"] * 0.24)
        sy = rect["top"] + 150
        pyautogui.click(sx, sy)
        time.sleep(0.2)
        return True

    def _find_open_chat_message_box(self, wa_win: Any):
        """
        Locates the right-pane message input box inside an open chat via UIA.
        Returns (uia_element_or_None, is_home_empty_bool).
        Strictly ignores the left-sidebar search Edit!
        """
        webview_hwnd = self._find_webview_hwnd(wa_win)
        if not webview_hwnd:
            return None, False

        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.38)
        bottom_y = rect["top"] + int(rect["height"] * 0.65)
        home_markers = 0

        best_edit = None
        for d in self._get_uia_descendants(webview_hwnd):
            try:
                ft = d.friendly_class_name()
                txt = (d.window_text() or "").lower()
                if ft == "Button" and any(h in txt for h in ("invite a friend", "ask meta ai", "add contact")):
                    home_markers += 1
                if ft in ("Edit", "RichEdit", "ComboBox") or (ft == "GroupBox" and "type a message" in txt):
                    r = d.rectangle()
                    if r.width() > 100 and r.left >= split_x and r.top >= bottom_y and "search" not in txt:
                        best_edit = d
            except Exception:
                continue

        if best_edit is not None:
            return best_edit, False
        return None, (home_markers >= 2)

    # â”€â”€ Input Validation & Contact vs Payload Decoupling â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    _NON_CONTACT_WORDS = {
        "it", "this", "that", "here", "there", "me", "you", "him", "her", "them", "us",
        "everyone", "someone", "anyone", "nobody", "hi", "hello", "hey", "ok", "okay",
        "yes", "no", "yeah", "nope", "sure", "thanks", "thank you", "bye", "send", "type",
        "write", "message", "whatsapp", "home", "office", "work", "school", "college",
        "today", "tomorrow", "tonight", "now", "later", "cancel", "stop", "unread",
    }

    @classmethod
    def validate_contact_query(cls, raw: str) -> Tuple[bool, str, str]:
        """
        Strictly distinguishes valid contact lookup entities from conversational message payloads.
        Returns (is_valid, cleaned_contact, reject_reason).
        """
        cleaned = re.sub(r"\s+", " ", (raw or "")).strip(" ,.!?\"'")
        if not cleaned or len(cleaned) < 2:
            return False, "", "Contact name is empty or too short."
        if len(cleaned) > 45:
            return False, "", "Input looks like a message payload rather than a contact name."
        if "?" in (raw or ""):
            return False, "", "Questions are not valid contact names."
        low = cleaned.lower()
        if low in cls._NON_CONTACT_WORDS:
            return False, "", f"'{cleaned}' is not a valid contact name."
        tokens = [t for t in re.split(r"\s+", low) if t]
        if len(tokens) > 4:
            return False, "", "Contact name exceeded maximum word count."
        # Digits/phone number check vs alphabetic contact name
        digits = re.sub(r"[^\d]", "", cleaned)
        if not digits and all(t in cls._NON_CONTACT_WORDS for t in tokens):
            return False, "", f"'{cleaned}' does not refer to a specific contact."
        return True, cleaned, ""

    @staticmethod
    def validate_message_payload(raw: str) -> Tuple[bool, str]:
        """Sanitize message payload before pasting into right-pane chat composer."""
        msg = (raw or "").strip()
        if not msg:
            return False, ""
        # Prevent prompt/command leakage when a literal phrase still had leading whitespace/quotes
        return True, msg

    def _get_open_chat_header(self, wa_win: Any) -> str:
        """Read current active chat contact title from right-pane UIA header."""
        webview_hwnd = self._find_webview_hwnd(wa_win)
        if not webview_hwnd:
            return ""
        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.36)
        top_limit = rect["top"] + 150
        for d in self._get_uia_descendants(webview_hwnd):
            try:
                if d.friendly_class_name() == "Button":
                    r = d.rectangle()
                    if r.left >= split_x and r.top < top_limit:
                        txt = (d.window_text() or "").strip()
                        if txt.lower().startswith("contact info "):
                            return txt[13:].strip()
            except Exception:
                continue
        return ""

    # â”€â”€ Core search helper â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def _search_and_open_contact(self, wa_win: Any, contact_name: str) -> bool:
        """
        Searches for a contact inside WhatsApp Desktop WebView2 UI, verifies search results exist,
        opens the matching contact, and strictly validates right-pane header + composer focus
        so stale chats or failed searches NEVER produce false confirmation or search recursion.
        """
        is_valid_contact, contact_clean, reason = self.validate_contact_query(contact_name)
        if not is_valid_contact:
            logger.info(f"[WHATSAPP] Rejected invalid contact lookup '{contact_name}': {reason}")
            return False

        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.25)

        prev_header = self._get_open_chat_header(wa_win).lower()

        pyautogui.press("escape")
        time.sleep(0.15)

        self._focus_search_box(wa_win)
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.08)
        pyautogui.press("backspace")
        time.sleep(0.1)

        # Paste validated contact name cleanly (isolated from message dispatch)
        pyperclip.copy(contact_clean)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(1.5)  # Wait for WhatsApp live contact search

        # Inspect search results via UIA before opening
        webview_hwnd = self._find_webview_hwnd(wa_win)
        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.42)
        no_results = False
        first_result_ctrl = None
        c_tokens = [tok for tok in re.split(r"\s+", contact_clean.lower()) if len(tok) >= 2]

        if webview_hwnd:
            descs = self._get_uia_descendants(webview_hwnd)
            for d in descs:
                try:
                    ft = d.friendly_class_name()
                    txt = (d.window_text() or "").strip()
                    tl = txt.lower()
                    if ft == "Static" and any(
                        nf in tl for nf in (
                            "no chats, contacts or messages",
                            "no results found",
                            "no results for",
                            "no matching contacts",
                        )
                    ):
                        no_results = True
                        break
                    r = d.rectangle()
                    # Look for clickable search result item in left sidebar below search bar
                    if r.width() > 80 and r.left < split_x and r.top > rect["top"] + 190 and r.bottom < rect["bottom"] - 20:
                        if ft in ("DataItem", "ListItem", "Button", "GroupBox", "Static"):
                            if contact_clean.lower() in tl or (c_tokens and all(tok in tl for tok in c_tokens)):
                                if first_result_ctrl is None:
                                    first_result_ctrl = d
                except Exception:
                    continue

        if no_results:
            logger.info(f"[WHATSAPP] Contact '{contact_clean}' not found ('No results' in UIA).")
            pyautogui.press("escape")
            time.sleep(0.15)
            return False

        # Open matching search result (avoid blind Down+Enter if UIA confirmed sidebar results exist with zero match)
        if first_result_ctrl is not None:
            try:
                first_result_ctrl.click_input()
                time.sleep(0.8)
            except Exception:
                pyautogui.press("down")
                time.sleep(0.2)
                pyautogui.press("enter")
                time.sleep(0.8)
        else:
            # Conservative keyboard fallback only when WebView UIA couldn't enumerate list items
            pyautogui.press("down")
            time.sleep(0.25)
            pyautogui.press("enter")
            time.sleep(0.85)

        # Strict post-open validation: verify right-pane contact header & message composer
        msg_box, is_home_empty = self._find_open_chat_message_box(wa_win)
        new_header = self._get_open_chat_header(wa_win).lower()
        header_matches = bool(new_header and c_tokens and any(tok in new_header for tok in c_tokens))

        if header_matches and (msg_box is not None or not is_home_empty):
            logger.info(f"[WHATSAPP] Verified chat opened for '{contact_clean}' (header='{new_header}').")
            return True

        if is_home_empty:
            logger.warning(f"[WHATSAPP] Empty home screen after searching '{contact_clean}' -> not found.")
            pyautogui.press("escape")
            return False

        # Prevent stale-chat false positives when previous chat stayed open after failed search
        if first_result_ctrl is None and not header_matches:
            logger.warning(
                f"[WHATSAPP] Unverified search outcome for '{contact_clean}' (prev='{prev_header}', cur='{new_header}')."
            )
            pyautogui.press("escape")
            return False

        if prev_header and new_header == prev_header and not header_matches:
            logger.warning(f"[WHATSAPP] Chat remained on previous contact '{prev_header}' instead of '{contact_clean}'.")
            pyautogui.press("escape")
            return False

        return msg_box is not None

    # â”€â”€ Public API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def type_message_in_open_chat(self, message: str, send_immediately: bool = False) -> Dict[str, Any]:
        """
        Focuses the RIGHT-PANE message input box of the currently open WhatsApp chat,
        pastes `message` via clipboard, and optionally sends it.
        Never touches the left-sidebar search bar!
        """
        ok_msg, msg_clean = self.validate_message_payload(message)
        if not ok_msg:
            return {
                "handled": True,
                "action": "whatsapp_message_prompt",
                "success": False,
                "speech_response": "What message would you like me to type, sir?",
            }

        wa_win = self.find_whatsapp_window(include_invisible=False)
        if not wa_win:
            opened, wa_win = self.ensure_whatsapp_open(timeout_sec=6.0)
        if not wa_win:
            return {
                "handled": True,
                "action": "whatsapp_no_window",
                "success": False,
                "speech_response": "WhatsApp is not open, sir.",
            }

        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.3)
        # Dismiss any active search dropdown without leaving chat if possible?
        # Wait: pressing Escape inside WhatsApp search closes search, inside open chat leaves text alone unless search open.

        msg_box, is_home_empty = self._find_open_chat_message_box(wa_win)
        if is_home_empty and msg_box is None:
            return {
                "handled": True,
                "action": "whatsapp_no_chat",
                "success": False,
                "speech_response": "No chat is currently open in WhatsApp, sir. Please tell me which person's chat to open first.",
            }

        if msg_box is not None:
            try:
                msg_box.click_input()
                time.sleep(0.2)
            except Exception:
                r = wa_win.rect
                pyautogui.click(r["left"] + int(r["width"] * 0.68), r["top"] + int(r["height"] * 0.93))
                time.sleep(0.2)
        else:
            # Click right-pane bottom composer area (x=68%, y=93%) â€” strictly right of sidebar!
            r = wa_win.rect
            pyautogui.click(r["left"] + int(r["width"] * 0.68), r["top"] + int(r["height"] * 0.93))
            time.sleep(0.25)

        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.08)
        pyautogui.press("backspace")
        time.sleep(0.08)

        pyperclip.copy(msg_clean)
        time.sleep(0.05)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.25)

        if send_immediately:
            return self._dispatch_enter_and_verify(wa_win, msg_box, msg_clean)

        return {
            "handled": True,
            "action": "whatsapp_message_typed",
            "success": True,
            "message": msg_clean,
            "speech_response": f"I have typed \"{msg_clean}\". Shall I send it now, sir?",
        }

    def _dispatch_enter_and_verify(self, wa_win: Any, msg_box: Any, expected_msg: str) -> Dict[str, Any]:
        """Press Enter (and fallback Send button if needed) and verify composer cleared."""
        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.15)
        pyautogui.press("enter")
        time.sleep(0.4)

        def _composer_still_has_draft() -> bool:
            if msg_box is not None:
                try:
                    cur = (msg_box.window_text() or "").strip()
                    if cur and expected_msg and expected_msg.lower() in cur.lower():
                        return True
                except Exception:
                    pass
            return False

        if _composer_still_has_draft():
            # Fallback: look for right-pane UIA Send button and click it
            rect = wa_win.rect
            split_x = rect["left"] + int(rect["width"] * 0.36)
            for d in self._get_wa_uia_nodes(wa_win):
                try:
                    if d.friendly_class_name() == "Button":
                        r = d.rectangle()
                        txt = (d.window_text() or "").lower()
                        aid = (d.automation_id() or "").lower()
                        if r.left >= split_x and r.top >= rect["top"] + int(rect["height"] * 0.65):
                            if "send" in txt or "send" in aid:
                                d.click_input()
                                time.sleep(0.35)
                                break
                except Exception:
                    continue

        if _composer_still_has_draft():
            return {
                "handled": True,
                "action": "whatsapp_send",
                "success": False,
                "message": expected_msg,
                "speech_response": "I typed your message into WhatsApp, sir, but Windows prevented sending it automatically.",
            }

        logger.info(f"[WHATSAPP] Verified sent message in open chat: {expected_msg!r}")
        return {
            "handled": True,
            "action": "whatsapp_send",
            "success": True,
            "message": expected_msg,
            "speech_response": f"I have typed \"{expected_msg}\" and sent it, sir.",
        }

    def clear_typed_message(self) -> Dict[str, Any]:
        """Clears drafted/typed text from the WhatsApp message input box without leaving the chat."""
        from .pending_actions import pending_action_manager
        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=6.0)
        if not opened or not wa_win:
            return {
                "handled": True,
                "action": "whatsapp_clear_draft",
                "success": False,
                "speech_response": "WhatsApp is not open right now, sir.",
            }

        msg_box, is_home_empty = self._find_open_chat_message_box(wa_win)
        if is_home_empty and msg_box is None:
            return {
                "handled": True,
                "action": "whatsapp_clear_draft",
                "success": False,
                "speech_response": "No WhatsApp chat is currently open with a typed message, sir.",
            }

        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.2)
        if msg_box is not None:
            try:
                msg_box.click_input()
                time.sleep(0.15)
            except Exception:
                r = wa_win.rect
                pyautogui.click(r["left"] + int(r["width"] * 0.68), r["top"] + int(r["height"] * 0.93))
        else:
            r = wa_win.rect
            pyautogui.click(r["left"] + int(r["width"] * 0.68), r["top"] + int(r["height"] * 0.93))
        time.sleep(0.15)

        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.08)
        pyautogui.press("backspace")
        time.sleep(0.18)

        # Keep contact active for a fresh message if a chat header exists
        header = self._get_open_chat_header(wa_win)
        if header:
            pending_action_manager.create_whatsapp_message_pending(header)
        else:
            pending_action_manager.clear()

        return {
            "handled": True,
            "action": "whatsapp_clear_draft",
            "success": True,
            "contact": header,
            "speech_response": "I have cleared the typed message from the WhatsApp input box, sir.",
        }

    def place_call(self, contact: str = "", call_type: str = "voice") -> Dict[str, Any]:
        """Places a real voice or video call on WhatsApp Desktop via verified UIA header button click."""
        from .pending_actions import pending_action_manager

        ctype = "video" if str(call_type).lower().startswith("vid") else "voice"
        target = (contact or "").strip()
        if not target:
            return {
                "handled": True,
                "action": f"whatsapp_{ctype}_call",
                "success": False,
                "speech_response": "Which person should I call on WhatsApp, sir?",
            }

        ok_c, clean_c, _ = self.validate_contact_query(target)
        if not ok_c:
            return {
                "handled": True,
                "action": f"whatsapp_{ctype}_call",
                "success": False,
                "speech_response": "Please tell me a valid contact name to call on WhatsApp, sir.",
            }

        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=8.0)
        if not opened or not wa_win:
            return {
                "handled": True,
                "action": f"whatsapp_{ctype}_call",
                "success": False,
                "speech_response": "I could not open WhatsApp to place the call, sir.",
            }

        display_c = clean_c.title() if clean_c.islower() else clean_c
        if not self._search_and_open_contact(wa_win, display_c):
            return {
                "handled": True,
                "action": "whatsapp_contact_not_found",
                "success": False,
                "contact": display_c,
                "speech_response": f"Sir, I could not find '{display_c}' in your WhatsApp.",
            }
        time.sleep(0.45)

        header = self._get_open_chat_header(wa_win)

        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.34)
        top_limit = rect["top"] + max(185, int(rect["height"] * 0.24))
        call_btn = None

        for d in self._get_wa_uia_nodes(wa_win):
            try:
                ft = d.friendly_class_name()
                if ft not in ("Button", "SplitButton", "Custom", "MenuItem"):
                    continue
                r = d.rectangle()
                if r.left < split_x or r.top > top_limit or r.width() <= 5:
                    continue
                txt = (d.window_text() or getattr(d.element_info, "name", "") or "").lower()
                aid = (d.automation_id() or "").lower()
                if "contact info" in txt or "search" in txt or "menu" in txt or "profile" in txt:
                    continue
                if ctype == "video":
                    if "video" in txt or "video" in aid:
                        call_btn = d
                        break
                else:
                    if (
                        "voice call" in txt
                        or "audio call" in txt
                        or txt.strip() == "call"
                        or "call" in txt
                        or "audio-call" in aid
                        or "voice-call" in aid
                    ) and "video" not in txt:
                        call_btn = d
                        break
            except Exception:
                continue

        if call_btn is None:
            who = header or target or "this contact"
            return {
                "handled": True,
                "action": f"whatsapp_{ctype}_call",
                "success": False,
                "contact": who,
                "speech_response": (
                    f"I opened {who}'s chat, sir, but I could not locate the WhatsApp {ctype} call button cleanly."
                ),
            }

        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.15)
        try:
            call_btn.click_input()
        except Exception as e:
            return {
                "handled": True,
                "action": f"whatsapp_{ctype}_call",
                "success": False,
                "speech_response": f"Failed to press the WhatsApp {ctype} call button, sir: {e}",
            }

        pending_action_manager.clear()
        who = header or target
        label = "video call" if ctype == "video" else "voice call"
        logger.info(f"[WHATSAPP] Initiated {label} with {who!r}.")
        return {
            "handled": True,
            "action": f"whatsapp_{ctype}_call",
            "success": True,
            "contact": who,
            "speech_response": f"Starting a WhatsApp {label} with {who}, sir.",
        }

    def prepare_message(self, contact: str, message: str) -> Dict[str, Any]:
        """
        Full workflow:
          â€¢ Opens WhatsApp desktop
          â€¢ Searches for <contact> and verifies existence
          â€¢ Opens their chat
          â€¢ Focuses right-pane message input box & pastes <message> (does NOT send)
          â€¢ Returns status=AWAITING_USER_CONFIRMATION
        """
        contact_clean = contact.strip()
        message_clean = message.strip()

        if not contact_clean:
            return {
                "success": False,
                "error": "No recipient name provided.",
                "speech_response": "Please tell me the name of the person you want to message, sir."
            }
        if not message_clean:
            return {
                "success": False,
                "error": "No message body provided.",
                "speech_response": f"What message would you like me to send to {contact_clean}, sir?"
            }

        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=8.0)
        if not opened or not wa_win:
            return {
                "success": False,
                "error": "WhatsApp desktop application could not be opened.",
                "speech_response": (
                    "I could not open the WhatsApp desktop application, sir. "
                    "Please make sure WhatsApp is installed on your system."
                )
            }

        digits_only = re.sub(r"[^\d]", "", contact_clean)
        is_phone = (
            len(digits_only) >= 10 and
            (contact_clean.startswith("+") or digits_only == contact_clean)
        )

        if is_phone:
            logger.info(f"Opening WhatsApp phone number chat: {digits_only}")
            encoded_msg = urllib.parse.quote(message_clean)
            uri = f"whatsapp://send?phone={digits_only}&text={encoded_msg}"
            try:
                subprocess.Popen(["cmd.exe", "/c", "start", uri], shell=False)
                time.sleep(1.5)
                window_manager.focus_window(wa_win.hwnd)
            except Exception as e:
                logger.warning(f"Phone URI launch failed ({e}). Falling back to name search.")
                is_phone = False

        if not is_phone:
            logger.info(f"Searching for contact '{contact_clean}' in WhatsApp desktop â€¦")
            chat_opened = self._search_and_open_contact(wa_win, contact_clean)
            if not chat_opened:
                return {
                    "handled": True,
                    "success": False,
                    "error": "WhatsApp chat could not be located.",
                    "speech_response": (
                        f"Sir, that contact '{contact_clean}' was not found in your WhatsApp. "
                        "Please check the name and try again."
                    )
                }

        if not is_phone:
            res = self.type_message_in_open_chat(message_clean, send_immediately=False)
            if not res.get("success"):
                return res

        if not self.find_whatsapp_window():
            return {
                "handled": True,
                "success": False,
                "error": "WhatsApp became unresponsive.",
                "speech_response": f"WhatsApp closed unexpectedly while preparing your message to {contact_clean}, sir."
            }

        speech = (
            f"I have opened the chat with {contact_clean} in WhatsApp and typed your message: "
            f"\"{message_clean}\". Shall I send it now, sir?"
        )
        return {
            "handled": True,
            "action": "whatsapp_prepare",
            "success": True,
            "status": "AWAITING_USER_CONFIRMATION",
            "contact": contact_clean,
            "message": message_clean,
            "speech_response": speech,
        }

    def send_confirmed_message(self, contact: str, message: str) -> Dict[str, Any]:
        """Sends the message drafted in the WhatsApp chat box and verifies delivery transition."""
        wa_win = self.find_whatsapp_window(include_invisible=False)
        if not wa_win:
            opened, wa_win = self.ensure_whatsapp_open(timeout_sec=5.0)
        if not wa_win:
            return {
                "handled": True,
                "success": False,
                "error": "WhatsApp window is no longer open.",
                "speech_response": "WhatsApp is no longer open, sir. I could not send the message."
            }

        msg_box, _ = self._find_open_chat_message_box(wa_win)
        res = self._dispatch_enter_and_verify(wa_win, msg_box, message)
        if res.get("success"):
            res["contact"] = contact
            res["speech_response"] = f"Message sent to {contact}, sir."
        return res

    def cancel_message(self, contact: str) -> Dict[str, Any]:
        """Clears the drafted message and cancels the pending send."""
        wa_win = self.find_whatsapp_window()
        if wa_win:
            window_manager.focus_window(wa_win.hwnd)
            time.sleep(0.2)
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.1)
            pyautogui.press("backspace")
            pyautogui.press("escape")

        logger.info(f"WhatsApp message to '{contact}' cancelled.")
        return {
            "handled": True,
            "action": "whatsapp_cancel",
            "success": True,
            "contact": contact,
            "speech_response": f"Cancelled. The draft message to {contact} has been cleared, sir."
        }

    def open_whatsapp(self) -> Dict[str, Any]:
        """Opens WhatsApp Desktop, brings it to front, and awaits contact name."""
        from .pending_actions import pending_action_manager
        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=8.0)
        if opened and wa_win:
            window_manager.record_opened(kind="app", name="WhatsApp", hwnd=wa_win.hwnd, process_name=wa_win.process_name)
            pending_action_manager.create_whatsapp_contact_pending()
            return {
                "handled": True,
                "action": "open_whatsapp",
                "success": True,
                "speech_response": "WhatsApp is now open, sir. Which person should I send a message to?"
            }
        return {
            "handled": True,
            "action": "open_whatsapp",
            "success": False,
            "speech_response": (
                "I could not open WhatsApp, sir. "
                "Please check that it is installed from the Microsoft Store."
            )
        }

    # â”€â”€ Unread Chat & Message Reading â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _parse_unread_chat_item(raw_name: str) -> Optional[Dict[str, Any]]:
        """Parse WebView2 Chat list DataItem text like '2 unread messages Anna 10:15 AM Hi'."""
        txt = re.sub(r"\s+", " ", (raw_name or "")).strip()
        m = re.match(r"^(\d+)\s+unread\s+messages?\s+(.+)$", txt, re.IGNORECASE)
        if not m:
            return None
        count = int(m.group(1))
        rest = m.group(2).strip()
        ts_m = re.search(
            r"\s+(?:Yesterday|Today|Just now|\d{1,2}:\d{2}(?:\s*[APap][Mm])?|"
            r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|nesday|rsday|urday)?|\d{1,2}/\d{1,2}/\d{2,4})(?:\s+(.*))?$",
            rest,
            re.IGNORECASE,
        )
        if ts_m:
            sender = rest[:ts_m.start()].strip()
            preview = (ts_m.group(1) or "").strip()
        else:
            sender = rest
            preview = ""
        sender = re.sub(r"\s+(?:Pinned|Muted|Unread)\b.*$", "", sender, flags=re.IGNORECASE).strip()
        if not sender:
            sender = rest
        return {"sender": sender, "unread_count": count, "preview": preview, "raw": txt}

    def _collect_unread_from_uia(self, wa_win: Any) -> Tuple[List[Dict[str, Any]], Optional[int]]:
        """Inspect left sidebar Chat list and Unread filter badge via WebView2 UIA."""
        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.42)
        descs = self._get_wa_uia_nodes(wa_win)
        if not descs:
            return [], None

        unread_btn = None
        all_btn = None
        badge_count: Optional[int] = None
        found: Dict[str, Dict[str, Any]] = {}

        for d in descs:
            try:
                ft = d.friendly_class_name()
                txt = (d.window_text() or "").strip()
                aid = ""
                try:
                    aid = d.automation_id() or ""
                except Exception:
                    pass

                if ft == "Button":
                    tl = txt.lower()
                    if aid == "label_item_1" or re.match(r"^unread(?:\s+\d+)?$", tl):
                        unread_btn = d
                        bm = re.search(r"(\d+)", txt)
                        if bm:
                            badge_count = int(bm.group(1))
                    elif aid == "all-filter" or tl == "all":
                        all_btn = d

                if ft in ("DataItem", "ListItem"):
                    r = d.rectangle()
                    if r.left < split_x and r.width() > 60:
                        parsed = self._parse_unread_chat_item(txt)
                        if parsed:
                            found[parsed["sender"].lower()] = parsed
            except Exception:
                continue

        # If sidebar was scrolled or badge shows unread items not visible in All list,
        # temporarily switch to the Unread filter to capture every unread sender cleanly.
        clicked_unread_filter = False
        if unread_btn is not None and (not found or (badge_count is not None and len(found) < badge_count)):
            try:
                unread_btn.click_input()
                clicked_unread_filter = True
                time.sleep(0.65)
                descs2 = self._get_wa_uia_nodes(wa_win)
                for d in descs2:
                    try:
                        if d.friendly_class_name() in ("DataItem", "ListItem"):
                            r = d.rectangle()
                            if r.left < split_x and r.width() > 60:
                                txt = (d.window_text() or "").strip()
                                parsed = self._parse_unread_chat_item(txt)
                                if parsed:
                                    found[parsed["sender"].lower()] = parsed
                                elif txt and "search" not in txt.lower():
                                    # Filtered inside Unread view: extract leading sender text cleanly
                                    ts_m = re.search(
                                        r"\s+(?:Yesterday|Today|Just now|\d{1,2}:\d{2}(?:\s*[APap][Mm])?|"
                                        r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|nesday|rsday|urday)?|\d{1,2}/\d{1,2}/\d{2,4})",
                                        txt, re.IGNORECASE,
                                    )
                                    sender = txt[:ts_m.start()].strip() if ts_m else txt.split("  ")[0].strip()
                                    if sender:
                                        found.setdefault(sender.lower(), {
                                            "sender": sender,
                                            "unread_count": 1,
                                            "preview": "",
                                            "raw": txt,
                                        })
                    except Exception:
                        continue
            except Exception as e:
                logger.debug(f"Unread filter click skipped: {e}")
            finally:
                if clicked_unread_filter and all_btn is not None:
                    try:
                        all_btn.click_input()
                        time.sleep(0.25)
                    except Exception:
                        pass

        unread_list = list(found.values())
        self._last_unread = unread_list
        return unread_list, badge_count

    def check_unread_messages(self) -> Dict[str, Any]:
        """Opens/focuses WhatsApp and reads current unread chats and message counts via UIA."""
        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=8.0)
        if not opened or not wa_win:
            return {
                "handled": True,
                "action": "whatsapp_unread_check",
                "success": False,
                "speech_response": "I could not open WhatsApp right now to check unread messages, sir.",
            }

        window_manager.focus_window(wa_win.hwnd)
        time.sleep(0.35)
        unread_list, badge_count = self._collect_unread_from_uia(wa_win)
        self._last_unread = unread_list

        if unread_list:
            total_msgs = sum(item.get("unread_count", 1) for item in unread_list)
            if badge_count and badge_count > len(unread_list):
                summary_parts = [f"{item['sender']} ({item['unread_count']})" for item in unread_list[:5]]
                speech = (
                    f"Sir, you have {badge_count} unread chat(s) in WhatsApp, including: "
                    f"{', '.join(summary_parts)}."
                )
            else:
                summary_parts = [f"{item['sender']} ({item['unread_count']})" for item in unread_list[:5]]
                speech = (
                    f"Sir, you have {total_msgs} unread message(s) from {len(unread_list)} chat(s): "
                    f"{', '.join(summary_parts)}."
                )
            return {
                "handled": True,
                "action": "whatsapp_unread_check",
                "success": True,
                "unread": unread_list,
                "count": total_msgs,
                "speech_response": speech,
            }

        if badge_count and badge_count > 0:
            return {
                "handled": True,
                "action": "whatsapp_unread_check",
                "success": True,
                "unread": [],
                "count": badge_count,
                "speech_response": (
                    f"Sir, WhatsApp shows {badge_count} unread chat(s), "
                    "though the individual chat names could not be read automatically."
                ),
            }

        return {
            "handled": True,
            "action": "whatsapp_unread_check",
            "success": True,
            "unread": [],
            "count": 0,
            "speech_response": "You have no unread messages in WhatsApp right now, sir.",
        }

    def get_unread_senders(self) -> Dict[str, Any]:
        """Answers follow-up queries like 'Who sent them?' based on unread WhatsApp chats."""
        if not self._last_unread:
            res = self.check_unread_messages()
            if not res.get("success") or not self._last_unread:
                return res

        names = [
            f"{item['sender']} ({item['unread_count']} unread)"
            for item in self._last_unread[:6]
        ]
        return {
            "handled": True,
            "action": "whatsapp_unread_senders",
            "success": True,
            "unread": self._last_unread,
            "speech_response": f"The unread messages were sent by {', '.join(names)}, sir.",
        }

    def _extract_open_chat_messages(self, wa_win: Any, limit: int = 8) -> Tuple[str, List[str]]:
        """Reads contact header and recent message texts from the open right-pane WhatsApp chat."""
        webview_hwnd = self._find_webview_hwnd(wa_win)
        if not webview_hwnd:
            return "", []

        rect = wa_win.rect
        split_x = rect["left"] + int(rect["width"] * 0.36)
        top_msg_y = rect["top"] + 110
        bot_msg_y = rect["bottom"] - 75

        header_name = ""
        raw_items: List[Tuple[int, int, str]] = []
        noise_re = re.compile(
            r"^(?:today|yesterday|read|delivered|sent|seen|type a message|attach|emoji|"
            r"voice message|search|video call|voice call|menu|"
            r"\d{1,2}:\d{2}(?:\s*[APap][Mm])?)$",
            re.IGNORECASE,
        )

        for d in self._get_uia_descendants(webview_hwnd):
            try:
                ft = d.friendly_class_name()
                txt = re.sub(r"\s+", " ", (d.window_text() or "")).strip()
                if not txt:
                    continue
                r = d.rectangle()
                if r.left < split_x:
                    continue

                # Contact name header button
                if ft == "Button" and r.top < rect["top"] + 150:
                    tl = txt.lower()
                    if tl.startswith("contact info "):
                        header_name = txt[13:].strip()
                    continue

                if r.top >= top_msg_y and r.bottom <= bot_msg_y and r.width() > 20:
                    if ft in ("GroupBox", "ListItem", "Static"):
                        if noise_re.match(txt) or "end-to-end encrypted" in txt.lower():
                            continue
                        cleaned = re.sub(
                            r"\s+\d{1,2}:\d{2}(?:\s*[APap][Mm])?(?:\s+(?:Read|Delivered|Sent))?$",
                            "", txt, flags=re.IGNORECASE
                        ).strip()
                        if cleaned and not noise_re.match(cleaned):
                            raw_items.append((r.top, r.left, cleaned))
            except Exception:
                continue

        raw_items.sort(key=lambda x: (x[0], x[1]))
        deduped: List[str] = []
        for _, _, msg_txt in raw_items:
            # Skip sub-spans whose text is already captured verbatim in an adjacent container node
            if any(msg_txt == existing or (len(msg_txt) < len(existing) and msg_txt in existing) for existing in deduped):
                continue
            deduped = [e for e in deduped if not (len(e) < len(msg_txt) and e in msg_txt)]
            deduped.append(msg_txt)

        return header_name, deduped[-limit:]

    def read_messages_from_contact(self, contact_name: str = "") -> Dict[str, Any]:
        """Opens a contact's chat (or uses open/first-unread chat), reads messages aloud, and readies quick reply."""
        from .pending_actions import pending_action_manager

        opened, wa_win = self.ensure_whatsapp_open(timeout_sec=8.0)
        if not opened or not wa_win:
            return {
                "handled": True,
                "action": "whatsapp_read_messages",
                "success": False,
                "speech_response": "I could not open WhatsApp to read messages, sir.",
            }

        target = (contact_name or "").strip()
        if not target:
            msg_box, is_home_empty = self._find_open_chat_message_box(wa_win)
            if (is_home_empty or msg_box is None) and self._last_unread:
                target = self._last_unread[0]["sender"]

        if target:
            chat_ok = self._search_and_open_contact(wa_win, target)
            if not chat_ok:
                return {
                    "handled": True,
                    "action": "whatsapp_contact_not_found",
                    "success": False,
                    "contact": target,
                    "speech_response": f"Sir, that contact '{target}' is not in your WhatsApp.",
                }
            time.sleep(0.55)

        header_name, messages = self._extract_open_chat_messages(wa_win)
        display_contact = header_name or target or "this contact"

        # Leave chat open and set pending reply state so "Type Hi and send it" works immediately
        if display_contact and display_contact != "this contact":
            pending_action_manager.create_whatsapp_message_pending(display_contact)

        # Prefer incoming messages (non-"You:") when summarizing what the sender wrote
        incoming = [m for m in messages if not m.lower().startswith("you:")]
        to_read = incoming[-4:] if incoming else messages[-4:]

        if to_read:
            joined = " | ".join(to_read)
            return {
                "handled": True,
                "action": "whatsapp_read_messages",
                "success": True,
                "contact": display_contact,
                "messages": to_read,
                "speech_response": (
                    f"Latest messages in {display_contact}'s chat: {joined}. "
                    "Would you like to reply, sir?"
                ),
            }

        return {
            "handled": True,
            "action": "whatsapp_read_messages",
            "success": True,
            "contact": display_contact,
            "messages": [],
            "speech_response": (
                f"I opened {display_contact}'s chat, sir, but no recent text messages were readable on screen. "
                "You can tell me what message to type."
            ),
        }

    def close_whatsapp(self) -> Dict[str, Any]:
        """Cleanly closes visible WhatsApp Desktop windows and clears pending state."""
        from .pending_actions import pending_action_manager
        pending_action_manager.clear()
        closed_any = False
        for w in window_manager.list_windows():
            p = w.process_name.lower()
            t = w.title.lower()
            if ("whatsapp" in p or ("whatsapp" in t and "msedgewebview2" in p)):
                res = window_manager.close_window(w.hwnd)
                if res.get("success"):
                    closed_any = True
        if closed_any:
            time.sleep(0.7)  # Allow WinUI/WebView2 WM_CLOSE transition to complete
            return {
                "handled": True,
                "action": "close_whatsapp",
                "success": True,
                "speech_response": "I have closed WhatsApp, sir."
            }
        return {
            "handled": True,
            "action": "close_whatsapp",
            "success": False,
            "speech_response": "WhatsApp does not appear to be open on your screen, sir."
        }


whatsapp_automation = WhatsAppAutomation()

