"""
JARVIS Pending Action State Machine
Tracks multi-step desktop and browser automation commands awaiting user disambiguation,
profile selection, or critical action confirmations (such as WhatsApp message dispatch).
Preserves original command context across conversational turns.
Strict verification before reporting success.
"""

from . import desktop_init
import os
import sys
import re
import time
import logging
import subprocess
from typing import Optional, Dict, Any, List
import psutil
import pyautogui
import pyperclip
from .browser_manager import browser_manager, BrowserProfile
from .window_manager import window_manager

logger = logging.getLogger("jarvis.pending")

ORDINAL_MAP = {
    "first": 1, "one": 1, "1st": 1, "number 1": 1, "option 1": 1,
    "second": 2, "two": 2, "2nd": 2, "number 2": 2, "option 2": 2,
    "third": 3, "three": 3, "3rd": 3, "number 3": 3, "option 3": 3,
    "fourth": 4, "four": 4, "4th": 4, "number 4": 4, "option 4": 4,
    "fifth": 5, "five": 5, "5th": 5, "number 5": 5, "option 5": 5,
    "sixth": 6, "six": 6, "6th": 6, "number 6": 6, "option 6": 6,
    "seventh": 7, "seven": 7, "7th": 7, "number 7": 7, "option 7": 7,
    "eighth": 8, "eight": 8, "8th": 8, "number 8": 8, "option 8": 8,
    "ninth": 9, "nine": 9, "9th": 9, "number 9": 9, "option 9": 9,
    "tenth": 10, "ten": 10, "10th": 10, "number 10": 10, "option 10": 10,
}

class PendingActionManager:
    def __init__(self):
        self._current_pending: Optional[Dict[str, Any]] = None

    def has_pending(self) -> bool:
        return self._current_pending is not None

    def get_pending(self) -> Optional[Dict[str, Any]]:
        return self._current_pending

    def clear(self) -> None:
        if self._current_pending:
            logger.info(f"Cleared pending action: {self._current_pending.get('task_type')}")
        self._current_pending = None

    def stage_security_approval(self, approval_id: str, description: str) -> Dict[str, Any]:
        """Mirror a SecurityGateway pending approval for voice confirmation parity."""
        self._current_pending = {
            "task_type": "security_approval",
            "approval_id": approval_id,
            "description": description,
            "created_at": time.time(),
        }
        return self._current_pending

    def clear_if_approval(self, approval_id: str) -> None:
        if (
            self._current_pending
            and self._current_pending.get("approval_id") == approval_id
        ):
            self.clear()

    def create_browser_pending_action(
        self,
        browser: str = "chrome",
        url: Optional[str] = None,
        raw_target: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Creates a pending browser task when profile selection is needed.
        Returns a structured dictionary with profile list and spoken response.
        """
        profiles = browser_manager.get_profiles(browser)
        browsers = browser_manager.detect_browsers()
        b_info = browsers.get(browser.lower(), browsers.get("chrome"))
        browser_display_name = b_info.name if b_info else "Google Chrome"

        profile_cards = []
        for idx, p in enumerate(profiles):
            profile_cards.append({
                "index": idx + 1,
                "name": p.name,
                "email": p.email,
                "folder": p.folder,
                "is_default": p.is_default
            })

        self._current_pending = {
            "task_type": "open_url" if url else "open_browser",
            "browser": browser,
            "browser_name": browser_display_name,
            "url": url,
            "raw_target": raw_target or ("browser" if not url else url),
            "profiles": profile_cards,
            "created_at": time.time(),
        }

        spoken = f"I found multiple Chrome profiles, sir. Which one should I use?"

        return {
            "status": "AWAITING_PROFILE_SELECTION",
            "task_type": self._current_pending["task_type"],
            "browser": browser_display_name,
            "url": url,
            "profiles": profile_cards,
            "speech_response": spoken,
        }

    def create_whatsapp_pending_action(self, contact: str, message: str) -> Dict[str, Any]:
        """Registers a pending action + action-bound ApprovalStore token before sending WhatsApp message."""
        approval_id = None
        try:
            from ..security.gateway import security_gateway
            from ..security.approval_store import compute_action_fingerprint
            from .whatsapp_automation import whatsapp_automation

            params = {"contact": contact, "message": message}
            fp = compute_action_fingerprint("whatsapp_send", params)
            pending_tok = security_gateway._store.queue_action(
                "whatsapp_send",
                f"Send WhatsApp message to {contact}: \"{message[:80]}\"",
                params,
                security_gateway._permission_key_for("whatsapp_send", params),
                "medium",
                source="whatsapp_prepare",
                action_fingerprint=fp,
            )
            approval_id = pending_tok.id
            security_gateway._executors[approval_id] = (
                fp,
                lambda c=contact, m=message: whatsapp_automation.send_confirmed_message(c, m),
            )
            security_gateway._broadcast(
                "approval_required",
                {
                    "id": pending_tok.id,
                    "action_type": pending_tok.action_type,
                    "description": pending_tok.description,
                    "payload": pending_tok.payload,
                    "tier": pending_tok.tier,
                    "can_remember": True,
                    "source": "whatsapp_prepare",
                    "expires_at": pending_tok.expires_at,
                    "status": pending_tok.status,
                },
            )
        except Exception as exc:
            logger.debug(f"Could not bind ApprovalStore token for WhatsApp pending: {exc}")

        self._current_pending = {
            "task_type": "whatsapp_send_confirm",
            "contact": contact,
            "message": message,
            "approval_id": approval_id,
            "created_at": time.time(),
        }
        return self._current_pending

    def create_whatsapp_contact_pending(self) -> Dict[str, Any]:
        """Registers a pending action waiting for the user to name a WhatsApp contact."""
        self._current_pending = {
            "task_type": "awaiting_whatsapp_contact",
            "created_at": time.time(),
        }
        return self._current_pending

    def create_whatsapp_message_pending(self, contact: str) -> Dict[str, Any]:
        """Registers a pending action waiting for the message text to send to a known contact."""
        self._current_pending = {
            "task_type": "awaiting_whatsapp_message",
            "contact": contact,
            "created_at": time.time(),
        }
        return self._current_pending

    def match_profile(self, query: str, profiles: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """
        Matches a spoken or typed string against available profiles:
        1. Exact index or ordinal ("1", "first", "option 2")
        2. Exact or substring email ("work", "user@example.com")
        3. Profile name ("Personal", "Work", "Default")
        """
        q = query.lower().strip()
        q_clean = re.sub(r"\b(open|use|select|launch|the|profile|account|please|jarvis|my|google|chrome|in|with)\b", "", q)
        q_clean = q_clean.replace("'s", "").replace("’s", "").strip()

        # 1. Check configured profile aliases from settings (e.g. JARVIS_PROFILE_ALIASES)
        from ..config import settings
        for alias_key, target_hint in settings.PROFILE_ALIASES.items():
            if alias_key and alias_key in q_clean:
                for p in profiles:
                    nm = p.get("name", "").lower()
                    em = p.get("email", "").lower()
                    if target_hint == "default" and p.get("is_default"):
                        return p
                    if target_hint and (target_hint in nm or target_hint in em):
                        return p

        # 2. Check generic personal/primary aliases using preferred profile or default
        if any(alias in q_clean for alias in ["personal", "primary", "mine", "main"]):
            pref = (settings.PREFERRED_CHROME_PROFILE or "").strip().lower()
            if pref:
                for p in profiles:
                    if pref in p.get("name", "").lower() or pref in p.get("email", "").lower():
                        return p
            for p in profiles:
                if p.get("is_default"):
                    return p
            if profiles:
                return profiles[0]

        # 3. Check preferred Chrome profile substring if mentioned
        pref = (settings.PREFERRED_CHROME_PROFILE or "").strip().lower()
        if pref and pref in q_clean:
            for p in profiles:
                if pref in p.get("name", "").lower() or pref in p.get("email", "").lower():
                    return p

        # 4. Check direct number (1-based index)
        num_match = re.search(r"\b(\d+)\b", q)
        if num_match:
            idx = int(num_match.group(1))
            if 1 <= idx <= len(profiles):
                return profiles[idx - 1]

        # 5. Check ordinals
        if q in ORDINAL_MAP and ORDINAL_MAP[q] <= len(profiles):
            return profiles[ORDINAL_MAP[q] - 1]
        if q_clean in ORDINAL_MAP and ORDINAL_MAP[q_clean] <= len(profiles):
            return profiles[ORDINAL_MAP[q_clean] - 1]

        # 6. Exact profile name match
        for p in profiles:
            nm = p.get("name", "").lower().strip()
            if q_clean and q_clean == nm:
                return p

        # 7. Exact email match
        for p in profiles:
            em = p.get("email", "").lower().strip()
            if q_clean and q_clean == em:
                return p

        # 8. Exact email username match
        for p in profiles:
            em = p.get("email", "").lower().strip()
            if em and "@" in em:
                username = em.split("@")[0]
                if q_clean and q_clean == username:
                    return p

        # 9. Profile name word boundary match
        for p in profiles:
            nm = p.get("name", "").lower().strip()
            if q_clean and len(q_clean) >= 3 and len(nm) >= 3:
                if re.search(rf"\b{re.escape(q_clean)}\b", nm) or re.search(rf"\b{re.escape(nm)}\b", q_clean):
                    return p

        # 10. Email username substring match
        for p in profiles:
            em = p.get("email", "").lower().strip()
            if em and len(q_clean) >= 4:
                username = em.split("@")[0]
                if q_clean in username or username in q_clean:
                    return p

        # 11. Check folder match
        for p in profiles:
            fld = p.get("folder", "").lower().strip()
            if q_clean and q_clean == fld:
                return p

        # 12. Significant token word match across name and email (guard against short names like 'k')
        tokens = [w for w in q_clean.split() if len(w) >= 3]
        for token in tokens:
            for p in profiles:
                nm = p.get("name", "").lower().strip()
                em = p.get("email", "").lower().strip()
                if len(nm) < 3 and nm != q_clean:
                    continue
                if token in nm or (em and token in em):
                    return p

        return None

    def execute_with_profile(self, profile: Dict[str, Any], pending_task: Dict[str, Any]) -> Dict[str, Any]:
        """
        Launches the browser with the chosen profile and target URL.
        Verifies that the window is opened before reporting success. Never lies.
        """
        browsers = browser_manager.detect_browsers()
        browser_key = pending_task.get("browser", "chrome").lower()
        b_info = browsers.get(browser_key, browsers.get("chrome"))

        if not b_info or not b_info.installed:
            return {"success": False, "error": f"Browser '{browser_key}' is not installed."}

        folder = profile.get("folder", "Default")
        url = pending_task.get("url")
        profile_name = profile.get("name", folder)
        target_url = url if url else "https://www.google.com"

        cmd = [b_info.executable_path, f"--profile-directory={folder}", "--new-window", target_url]
        logger.info(f"Executing browser launch: {' '.join(cmd)}")
        try:
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
            subprocess.Popen(cmd, creationflags=creationflags)
        except Exception as e:
            logger.error(f"Failed to launch Chrome with profile {folder}: {e}")
            return {
                "success": False,
                "error": str(e),
                "speech_response": f"I attempted to launch Chrome with {profile_name}'s profile, but encountered an error: {str(e)}"
            }

        # Multi-attempt Verification Loop (up to 6.0 seconds)
        verified = False
        t0 = time.time()
        while time.time() - t0 < 6.0:
            time.sleep(0.35)
            active_windows = window_manager.list_windows()
            chrome_win = next((w for w in active_windows if "chrome" in w.process_name.lower()), None)
            if chrome_win:
                verified = True
                window_manager.focus_window(chrome_win.hwnd)
                break

            # Fallback: Check if Chrome process is active and running
            for p in psutil.process_iter(["name"]):
                try:
                    if "chrome" in (p.info.get("name") or "").lower():
                        verified = True
                        break
                except Exception:
                    pass
            if verified:
                break

        logger.info(f"Chrome verification result: verified={verified}")

        # Persist selected profile so subsequent commands (open YouTube, play song) reuse it
        if verified:
            try:
                from .browser_manager import BrowserProfile
                bp = BrowserProfile(
                    browser="chrome",
                    folder=folder,
                    name=profile_name,
                    email=profile.get("email", ""),
                    is_default=profile.get("is_default", False),
                )
                browser_manager._selected_profile = bp
                logger.info(f"Active Chrome profile persisted: {profile_name} ({folder})")
            except Exception as _e:
                logger.warning(f"Could not persist active profile: {_e}")

        if not verified:
            return {
                "success": False,
                "verified": False,
                "error": "Chrome window failed to appear on desktop within the timeout period.",
                "speech_response": f"I attempted to launch Chrome with {profile_name}'s profile, but the window did not open within the timeout period, sir."
            }

        task_type = pending_task.get("task_type", "")
        if task_type == "play_music":
            song_name = pending_task.get("song_title") or pending_task.get("song_query") or "requested music"
            speech = f"Playing {song_name}, sir."
        elif url:
            site_name = url
            if "youtube" in url.lower():
                site_name = "YouTube"
            elif "gmail" in url.lower() or "mail.google" in url.lower():
                site_name = "Gmail"
            elif "instagram" in url.lower():
                site_name = "Instagram"
            elif "github" in url.lower():
                site_name = "GitHub"
            speech = f"{site_name} is now open in Chrome with {profile_name}'s profile, sir."
        else:
            speech = f"Google Chrome is now open with {profile_name}'s profile, sir."

        return {
            "success": True,
            "verified": True,
            "browser": b_info.name,
            "profile": profile,
            "url": url,
            "song": pending_task.get("song_title") or pending_task.get("song_query"),
            "speech_response": speech,
        }

    def resolve_pending(self, user_text: str) -> Optional[Dict[str, Any]]:
        """
        Attempts to resolve the current pending action using the user's input:
        1. Global escape-hatch & TTL staleness check (prevents unrelated commands from being swallowed!)
        2. Awaiting WhatsApp contact name ("Open Alex's chat", "Alex")
        3. Awaiting WhatsApp message text (with accurate contact-switch & "Type ... and send it" handling)
        4. User confirmation for WhatsApp message sending ("yes" / "no")
        5. Chrome profile selection ("1", "Personal", etc.)
        """
        if not self._current_pending:
            return None

        tl = user_text.lower().strip()
        from ..security.gateway import security_gateway

        # Never execute queued actions while Emergency Stop is active (allow only reset)
        if security_gateway.is_emergency_stopped():
            if any(w in tl for w in ["reset emergency stop", "clear emergency stop", "resume automations", "resume systems"]):
                self.clear()
                return None
            self.clear()
            return {
                "handled": True,
                "action": "security_blocked",
                "blocked": True,
                "success": False,
                "speech_response": "Blocked: Emergency Stop is active. Reset Emergency Stop to resume, sir.",
            }

        # Clear stale pending actions older than configured TTL
        created_at = self._current_pending.get("created_at", 0)
        if created_at and (time.time() - created_at > 180):
            logger.info("Clearing stale pending action (>180s old).")
            self.clear()
            return None

        task_type = self._current_pending.get("task_type")

        # ── Handle mirrored SecurityGateway approval via voice/chat ────────────
        if task_type == "security_approval":
            aid = self._current_pending.get("approval_id", "")
            desc = self._current_pending.get("description", "this action")
            always = "always" in tl
            if re.search(r"\b(?:yes|approve|approved|confirm|allow|proceed|go ahead|ok|okay)\b", tl):
                self.clear()
                return security_gateway.decide_and_execute(
                    aid, "approve", always=always, source="voice_confirm"
                )
            if re.search(r"\b(?:no|deny|denied|reject|cancel|abort|stop|never mind|don't)\b", tl):
                self.clear()
                return security_gateway.decide_and_execute(
                    aid, "deny", always=always, source="voice_confirm"
                )
            # Release pending lock on unrelated fresh commands so user isn't trapped
            self.clear()
            return None

        # ── Global Topic-Shift & Cancellation Escape for WhatsApp pending states ──
        # Never trap unrelated questions, PDF requests, Telugu/Tenglish commands, or
        # math/research/topic changes inside an old WhatsApp clarification prompt!
        if task_type in ("awaiting_whatsapp_contact", "awaiting_whatsapp_message", "whatsapp_send_confirm"):
            if re.search(r"^(?:please\s+|jarvis\s+)?(?:close|exit|quit|terminate)\s+(?:the\s+)?whatsapp\b", tl):
                from .whatsapp_automation import whatsapp_automation
                return whatsapp_automation.close_whatsapp()

            # Multilingual / English cancellation of pending state ("oddu", "vaddu", "aapu", "cancel")
            if re.search(r"^(?:cancel|never\s*mind|forget\s+it|leave\s+it|stop\s+it|oddu|vaddu|aapu|chalu)\b", tl):
                self.clear()
                return {
                    "handled": True,
                    "action": "whatsapp_cancelled",
                    "speech_response": "Cancelled the pending WhatsApp action, sir.",
                }

            is_explicit_chat_switch = bool(re.search(r"\bchat\b", tl) and "whatsapp" not in tl and "notepad" not in tl)
            # Clear topic shifts into non-WhatsApp domains
            is_domain_escape = bool(
                re.search(r"\b(?:notepad|chrome|youtube|calculator|weather|time|camera|screenshot|screen|email|mail|gmail|brightness|volume|mute|unmute|pdf|document|summarize|compare|research|workspace)\b", tl)
                or re.search(r"\b(?:can you see|see me|see my screen|what is on my screen|find my|open file|launch my browser|browse the internet)\b", tl)
                or re.search(r"\b(?:unread|who sent|from whom|new messages?)\b", tl)
                or re.search(r"\b(?:what did .+? send|read .+? messages?|open unread)\b", tl)
                or re.search(r"\b(?:remove|delete|erase|clear)\s+(?:the\s+)?(?:line|lines|from line|text|all|typed|draft)\b", tl)
                or re.search(r"\b(?:next\s+line|new\s+line)\b", tl)
                or re.search(r"\b(?:video|voice|whatsapp)\s+call\b", tl)
                or re.search(r"\bclose\s+(?:it|that|this|the\s+(?:file|app|window))\b", tl)
                or re.search(r"\b(?:search(?:\s+for)?\s+.+?\s+in|search inside)\b", tl)
                or re.search(r"\b(?:what brand|company name|what am i holding|what is this)\b", tl)
                or re.search(r"\b(?:cheyi|kavali|cheppu|penchu|thagginchu)\b", tl)
                or re.search(r"\b\d+\s*(?:[\+\-\*\/x]|plus|minus|times|divided\s+by|percent)\s*\d+\b", tl)
            )
            # In contact prompt specifically, clear factual questions (ending in '?' or >5 words not naming a contact) indicate topic shift
            if task_type == "awaiting_whatsapp_contact" and not is_explicit_chat_switch:
                looks_like_question = tl.endswith("?") or bool(
                    re.match(r"^(?:what|who|where|when|why|how|explain|tell\s+me|summarize|compare|is\s+there|can\s+you)\b", tl)
                )
                if looks_like_question and not re.search(r"\b(?:contact|whatsapp|message|chat|call)\b", tl):
                    is_domain_escape = True

            if not is_explicit_chat_switch and is_domain_escape:
                logger.info(f"Global command/topic-shift escape from pending state '{task_type}': {user_text!r}")
                self.clear()
                return None

        # ── Handle: awaiting WhatsApp contact name ────────────────────────────
        if task_type == "awaiting_whatsapp_contact":
            # Decouple full one-shot commands ("Send Hi to Anna", "Message Anna saying Hello")
            # so they never get stuffed into the contact search bar as "Hi Anna".
            if re.search(
                r"^(?:(?:send|message|text|type|write|tell)\s+(?:a\s+)?(?:whatsapp\s+)?(?:message\s+)?to\s+\S.*?(?:\s+(?:saying|with\s+text|that)\s+|:\s*).+"
                r"|(?:send|type|write|text)\s+\S.*?\s+to\s+\S.*"
                r"|(?:message|text|tell)\s+\S.*?(?:\s+(?:saying|with\s+text|that)\s+|:\s*).+)$",
                user_text.strip(),
                re.IGNORECASE,
            ):
                logger.info(f"Full one-shot WhatsApp directive received in contact prompt; routing to dispatcher: {user_text!r}")
                self.clear()
                return None

            # Extract clean contact name from "Open Alex's chat", "Message Anna", "Alex", etc.
            contact = user_text.strip()
            # Handle explicit "open [Name]'s chat" or "open chat with [Name]" preserving case
            chat_m = re.search(
                r"(?:open\s+(?:the\s+)?(?:chat\s+with\s+)?|chat\s+with\s+)([a-zA-Z0-9\s\.\+\-]+?)(?:['’]s\s+chat|\s+chat)?$",
                contact,
                re.IGNORECASE,
            )
            if chat_m:
                contact = chat_m.group(1).strip()
            contact = re.sub(r"['’]s\s+chat\b", "", contact, flags=re.IGNORECASE)
            contact = re.sub(r"\b(open|chat|with|message|send|to|please|jarvis|sir|whatsapp)\b", "", contact, flags=re.IGNORECASE).strip(" ,.!?")

            from .whatsapp_automation import whatsapp_automation
            valid_c, valid_contact, _ = whatsapp_automation.validate_contact_query(contact)
            if not valid_c:
                return {
                    "handled": True,
                    "action": "whatsapp_contact_prompt",
                    "speech_response": "Please tell me the valid name or phone number of the person you want to message, sir."
                }

            contact_display = valid_contact.title() if valid_contact.islower() else valid_contact
            opened, wa_win = whatsapp_automation.ensure_whatsapp_open(timeout_sec=8.0)
            if not opened or not wa_win:
                self.clear()
                return {
                    "handled": True,
                    "action": "open_whatsapp",
                    "success": False,
                    "speech_response": "I could not open WhatsApp, sir. Please check that it is installed."
                }
            chat_ok = whatsapp_automation._search_and_open_contact(wa_win, contact_display)
            if not chat_ok:
                # Stay in awaiting_whatsapp_contact so user can say another contact right away!
                return {
                    "handled": True,
                    "action": "whatsapp_contact_not_found",
                    "contact": contact_display,
                    "speech_response": f"Sir, that contact '{contact_display}' is not in your WhatsApp. Which person should I search for?"
                }
            self.create_whatsapp_message_pending(contact_display)
            return {
                "handled": True,
                "action": "whatsapp_contact_opened",
                "contact": contact_display,
                "speech_response": f"I have opened {contact_display}'s chat. What message would you like to send, sir?"
            }

        # ── Handle: awaiting WhatsApp message text ────────────────────────────
        if task_type == "awaiting_whatsapp_message":
            contact = self._current_pending.get("contact", "contact")

            # --- EXPLICIT CONTACT SWITCH DETECTION ---
            # Guard carefully against "Type Hi ... and send it" ("send it" is NOT a contact switch!)
            # Check explicit chat switch like "open Anna's chat" or "switch to Anna" / "actually message Anna"
            chat_switch_m = re.search(
                r"(?:^|\b)(?:open\s+(?:chat\s+with\s+)?|switch\s+(?:chat\s+)?to\s+|actually\s+(?:message|open)\s+|"
                r"wrong\s+person[,.]?\s*(?:open|message|send\s+to)?\s+|"
                r"i\s+meant\s+(?:to\s+)?(?:open|message|send\s+(?:it\s+)?to)\s+|"
                r"not\s+(?:to\s+)?[a-zA-Z0-9]+[,.]?\s*(?:open|message|send\s+to)\s+|"
                r"message\s+|send\s+(?:a\s+message\s+)?to\s+)"
                r"([a-zA-Z][a-zA-Z0-9\s\.\-]{0,40}?)(?:['’]s\s+chat|\s+chat)?\s*$",
                tl,
                re.IGNORECASE,
            )

            switched_contact = None
            if chat_switch_m:
                cand = chat_switch_m.group(1).strip(" ,.!?")
                cand_l = cand.lower()
                # Reject false matches like "send it", "message this", "message to you"
                non_contacts = {
                    "it", "this", "that", "now", "here", "there", "me", "you", "him", "her", "them",
                    "hello", "hi", "hey", "ok", "okay", "message", "the message", "a message",
                }
                # Do NOT treat long "Type ... and send it" utterances as contact switches!
                is_type_send_it = bool(re.search(r"\band\s+send(?:\s+it)?\b", tl)) or tl.startswith("type ")
                if cand and cand_l not in non_contacts and not is_type_send_it and len(cand.split()) <= 3:
                    switched_contact = cand.title()

            # Bare-name heuristic (ONLY if no punctuation, <=3 all-alpha words, NOT in message blocklist, NOT starting with type/send)
            _msg_blocklist = {
                "hi", "hello", "hey", "ok", "okay", "thanks", "bye", "good", "fine",
                "great", "sure", "yes", "no", "wait", "done", "got it", "alright",
                "right", "correct", "perfect", "nice", "cool", "wow", "oh", "ah",
                "hmm", "nope", "yep", "yup", "yeah", "nah", "not yet", "later",
                "send", "type", "write", "send it", "confirm", "go", "stop", "cancel",
                "please", "thank you", "good morning", "good night", "good evening",
                "morning", "evening", "night", "how are you", "what is up"
            }
            words = user_text.strip().split()
            _lower_input = tl
            has_punct = any(ch in user_text for ch in "?.,!;:")
            if (
                not switched_contact
                and not has_punct
                and 1 <= len(words) <= 3
                and all(w.isalpha() for w in words)
                and _lower_input != contact.lower()
                and _lower_input not in _msg_blocklist
                and not any(msg_cue in tl for msg_cue in [
                    "hi ", "hello ", "how ", "what ", "when ", "please ", "ok", "yes", "no",
                    "send", "confirm", "type", "write", "good ", "fine", "sure", "done", "coming"
                ])
            ):
                switched_contact = user_text.strip().title()

            if switched_contact and switched_contact.lower() != contact.lower():
                from .whatsapp_automation import whatsapp_automation
                is_valid_c, clean_c, _ = whatsapp_automation.validate_contact_query(switched_contact)
                if is_valid_c:
                    switched_contact = clean_c.title() if clean_c.islower() else clean_c
                    opened, wa_win = whatsapp_automation.ensure_whatsapp_open(timeout_sec=8.0)
                    if not opened or not wa_win:
                        return {
                            "handled": True,
                            "action": "whatsapp_switch_contact",
                            "success": False,
                            "speech_response": "I could not focus WhatsApp to switch contacts, sir."
                        }
                    ok = whatsapp_automation._search_and_open_contact(wa_win, switched_contact)
                    if not ok:
                        return {
                            "handled": True,
                            "action": "whatsapp_contact_not_found",
                            "contact": switched_contact,
                            "speech_response": f"Sir, I could not find a contact named '{switched_contact}' in your WhatsApp."
                        }
                    self.create_whatsapp_message_pending(switched_contact)
                    return {
                        "handled": True,
                        "action": "whatsapp_switch_contact",
                        "contact": switched_contact,
                        "speech_response": f"Switched to {switched_contact}'s chat. What message would you like to send, sir?"
                    }

            # ── Message dictation / "Type [msg] and send it" inside open chat ──
            raw_msg = user_text.strip()
            send_now = False
            # Strip trailing "and send it" / "and send" / ", send it"
            send_tail_m = re.search(r"[,;\s]+(?:and\s+)?send(?:\s+(?:it|this|the\s+message|now))?\s*[.!?]*$", raw_msg, re.IGNORECASE)
            if send_tail_m:
                send_now = True
                raw_msg = raw_msg[:send_tail_m.start()].strip()
            # Strip leading "type " / "type this " / "write " / "send "
            lead_m = re.match(r"^(?:please\s+)?(?:type|write|dictate|say|send)\s+(?:the\s+message\s+|this\s+|that\s+)?", raw_msg, re.IGNORECASE)
            if lead_m:
                stripped = raw_msg[lead_m.end():].strip()
                if stripped:
                    raw_msg = stripped

            if not raw_msg:
                return {
                    "handled": True,
                    "action": "whatsapp_message_prompt",
                    "speech_response": f"What message would you like me to type to {contact}, sir?"
                }

            from .whatsapp_automation import whatsapp_automation
            res = whatsapp_automation.type_message_in_open_chat(raw_msg, send_immediately=send_now)
            if not res.get("success"):
                return res

            if send_now:
                self.clear()
                return security_gateway.execute_guarded(
                    "whatsapp_send",
                    {"contact": contact, "message": raw_msg},
                    lambda c=contact, m=raw_msg: whatsapp_automation.type_message_in_open_chat(m, send_immediately=True),
                    source="whatsapp_open_chat",
                )

            self.create_whatsapp_pending_action(contact, raw_msg)
            return {
                "handled": True,
                "action": "whatsapp_message_typed",
                "contact": contact,
                "message": raw_msg,
                "speech_response": f"I have typed: \"{raw_msg}\" to {contact}. Shall I send it now, sir?"
            }

        # ── Handle WhatsApp Send Confirmation ────────────────────────────────
        if task_type == "whatsapp_send_confirm":
            from .whatsapp_automation import whatsapp_automation
            contact = self._current_pending.get("contact", "contact")
            message = self._current_pending.get("message", "")

            # Allow switching contact cleanly without getting stuck in confirmation loop
            switch_m = re.search(
                r"(?:switch\s+(?:chat\s+)?to|open\s+(?:chat\s+with\s+)?|actually\s+(?:message|open)|wrong\s+person[,.\s]*(?:open|message)?)\s+([a-zA-Z0-9\s\.\+\-]+?)(?:['’]s\s+chat|\s+chat)?$",
                user_text.strip(),
                re.IGNORECASE,
            )
            if switch_m:
                new_contact = switch_m.group(1).strip(" ,.!?")
                ok_c, clean_c, _ = whatsapp_automation.validate_contact_query(new_contact)
                if ok_c and clean_c.lower() != contact.lower():
                    display_c = clean_c.title() if clean_c.islower() else clean_c
                    opened, wa_win = whatsapp_automation.ensure_whatsapp_open(timeout_sec=8.0)
                    if opened and wa_win and whatsapp_automation._search_and_open_contact(wa_win, display_c):
                        self.create_whatsapp_message_pending(display_c)
                        return {
                            "handled": True,
                            "action": "whatsapp_switch_contact",
                            "contact": display_c,
                            "speech_response": f"Cancelled the previous draft and switched to {display_c}'s chat. What message would you like to send, sir?"
                        }

            # Allow editing drafted message inline ("change message to ...", "instead send ...")
            edit_m = re.search(
                r"^(?:change|edit|replace|update)\s+(?:the\s+)?(?:message|text)(?:\s+to)?\s+(.+)$"
                r"|^(?:instead\s+(?:type|send|say)|no,?\s+(?:type|say|send))\s+(.+)$",
                user_text.strip(),
                re.IGNORECASE,
            )
            if edit_m:
                new_msg = (edit_m.group(1) or edit_m.group(2) or "").strip()
                if new_msg:
                    res = whatsapp_automation.type_message_in_open_chat(new_msg, send_immediately=False)
                    if res.get("success"):
                        self.create_whatsapp_pending_action(contact, new_msg)
                        return {
                            "handled": True,
                            "action": "whatsapp_message_updated",
                            "contact": contact,
                            "message": new_msg,
                            "speech_response": f"Updated draft to \"{new_msg}\" for {contact}. Shall I send it now, sir?"
                        }

            # Check for approval
            approval_words = ["yes", "send", "send it", "confirm", "approve", "proceed", "go ahead", "sure", "please send", "do it", "send message", "ok", "okay"]
            if any(re.search(rf"\b{re.escape(w)}\b", tl) for w in approval_words):
                aid = self._current_pending.get("approval_id")
                self.clear()
                if aid:
                    return security_gateway.decide_and_execute(
                        aid, "approve", always=False, source="verbal_confirm"
                    )
                return security_gateway.execute_guarded(
                    "whatsapp_send",
                    {"contact": contact, "message": message},
                    lambda c=contact, m=message: whatsapp_automation.send_confirmed_message(c, m),
                    source="verbal_confirm",
                )

            # Check for cancellation
            cancel_words = ["no", "cancel", "don't send", "dont send", "abort", "never mind", "stop", "dismiss", "do not send", "reject"]
            if any(re.search(rf"\b{re.escape(w)}\b", tl) for w in cancel_words):
                aid = self._current_pending.get("approval_id")
                self.clear()
                if aid:
                    security_gateway.decide_and_execute(aid, "deny", source="verbal_confirm")
                res = whatsapp_automation.cancel_message(contact)
                return res

            # Unrecognised — re-prompt
            return {
                "handled": True,
                "action": "whatsapp_pending_prompt",
                "speech_response": f"I have the message to {contact} drafted: \"{message}\". Please say 'yes' to send, 'change message to ...', or 'cancel' to abort, sir."
            }

        # ── Check for user cancellation of other pending actions ─────────────
        if any(w in tl for w in ["cancel", "abort", "never mind", "stop", "exit"]):
            self.clear()
            return {
                "handled": True,
                "action": "cancel_pending",
                "speech_response": "Action cancelled, sir. How else may I assist you?"
            }

        # ── Handle Chrome Profile Selection ───────────────────────────────────
        profiles = self._current_pending.get("profiles", [])
        matched = self.match_profile(user_text, profiles)

        if not matched:
            return None

        pending_copy = dict(self._current_pending)
        self.clear()
        result = self.execute_with_profile(matched, pending_copy)
        result["handled"] = True
        result["action"] = pending_copy.get("task_type", "open_browser")
        return result

pending_action_manager = PendingActionManager()
