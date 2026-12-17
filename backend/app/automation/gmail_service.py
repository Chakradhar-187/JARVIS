"""
JARVIS Gmail Integration Service
Uses Google OAuth2 (Installed App flow) to connect to Gmail.
Provides:
  - list unread emails (caching threadId, id, sender, subject)
  - fetch full email body (plain text + HTML-to-text fallback for marketing/order emails)
  - open exact email thread (`https://mail.google.com/mail/u/0/#inbox/<thread_id>`) in Chrome foreground
    using the matching Chrome profile for the authenticated Gmail account.
"""

import os
import re
import html
import json
import time
import logging
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional

logger = logging.getLogger("jarvis.gmail")

CREDENTIALS_DIR = Path(__file__).resolve().parent.parent.parent / "credentials"
CREDS_FILE = CREDENTIALS_DIR / "gmail_credentials.json"
TOKEN_FILE = CREDENTIALS_DIR / "gmail_token.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


class GmailService:
    def __init__(self):
        self._service = None
        self._last_auth_attempt: float = 0.0
        self._user_email: str = ""
        self._auth_error: str = ""
        self._auth_expired: bool = False
        self._last_emails: List[Dict[str, Any]] = []
        self._thread_cache: Dict[str, Dict[str, Any]] = {}
        self._last_opened_email: Optional[Dict[str, Any]] = None
        self._last_emails_fetch_time: float = 0.0
        self._CACHE_TTL: float = 60.0  # seconds before email cache is considered stale

    def get_auth_status(self) -> Dict[str, Any]:
        """Return safe non-secret Gmail OAuth authorization state."""
        creds_exists = CREDS_FILE.exists()
        token_exists = TOKEN_FILE.exists()
        authorized = self._service is not None
        if not authorized and creds_exists and token_exists and not self._auth_expired:
            authorized = self._ensure_service(allow_interactive=False)
        return {
            "configured": creds_exists,
            "token_present": token_exists,
            "authorized": authorized,
            "expired": self._auth_expired,
            "user_email": self._user_email,
            "auth_error": self._auth_error,
        }

    def reauthorize(self, timeout_seconds: int = 120) -> Dict[str, Any]:
        """Interactively re-run Gmail OAuth consent in browser and persist fresh token."""
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        self._service = None
        self._last_auth_attempt = 0.0
        self._auth_error = ""
        self._auth_expired = False
        ok = self._ensure_service(allow_interactive=True, timeout_seconds=timeout_seconds)
        if ok:
            return {
                "success": True,
                "user_email": self._user_email,
                "speech_response": f"Gmail re-authorized cleanly for {self._user_email or 'your account'}, sir.",
            }
        return {
            "success": False,
            "error": self._auth_error or "Gmail authorization did not complete.",
            "speech_response": self._auth_error or "Gmail authorization did not complete, sir.",
        }

    def _ensure_service(self, *, allow_interactive: bool = False, timeout_seconds: int = 90) -> bool:
        if self._service is not None:
            return True
        if not allow_interactive and self._last_auth_attempt and (time.time() - self._last_auth_attempt < 15.0):
            return False
        self._last_auth_attempt = time.time()

        if not CREDS_FILE.exists():
            self._auth_error = f"Gmail credentials file not found at {CREDS_FILE}."
            logger.error(self._auth_error)
            return False

        try:
            from google.oauth2.credentials import Credentials
            from google.auth.transport.requests import Request
            from google.auth.exceptions import RefreshError
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build

            creds = None
            if TOKEN_FILE.exists():
                creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

            if not creds or not creds.valid:
                need_browser_flow = False
                if creds and creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                        self._auth_expired = False
                        self._auth_error = ""
                    except RefreshError as ref_err:
                        self._auth_expired = True
                        self._auth_error = (
                            "Gmail OAuth token expired or was revoked (invalid_grant). "
                            "Say 'reconnect Gmail' or trigger Re-authorize Gmail to sign in again."
                        )
                        logger.warning(f"Gmail refresh failed ({ref_err}); quarantining stale token.")
                        try:
                            expired_bak = TOKEN_FILE.with_suffix(".json.expired")
                            if expired_bak.exists():
                                expired_bak.unlink()
                            TOKEN_FILE.replace(expired_bak)
                        except Exception:
                            pass
                        creds = None
                        need_browser_flow = True
                else:
                    need_browser_flow = True

                if need_browser_flow:
                    if not allow_interactive:
                        if not self._auth_error:
                            self._auth_error = (
                                "Gmail is not authorized yet. Say 'reconnect Gmail' or use Re-authorize Gmail to sign in."
                            )
                        return False
                    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
                    try:
                        creds = flow.run_local_server(
                            port=0,
                            open_browser=True,
                            timeout_seconds=timeout_seconds,
                            authorization_prompt_message="GMAIL_OAUTH_URL: {url}",
                            prompt="consent",
                            access_type="offline",
                        )
                    except TypeError:
                        creds = flow.run_local_server(
                            port=0,
                            open_browser=True,
                            prompt="consent",
                            access_type="offline",
                        )
                    self._auth_expired = False
                    self._auth_error = ""

                CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
                with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                    f.write(creds.to_json())

            self._service = build("gmail", "v1", credentials=creds)
            try:
                prof = self._service.users().getProfile(userId="me").execute()
                self._user_email = (prof.get("emailAddress") or "").strip().lower()
            except Exception:
                self._user_email = ""
            self._auth_expired = False
            self._auth_error = ""
            logger.info(f"Gmail service initialised successfully (account={self._user_email or 'me'}).")
            return True

        except Exception as e:
            self._auth_error = f"Gmail auth failed: {e}"
            logger.error(self._auth_error)
            return False

    # â”€â”€ Helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _html_to_text(raw_html: str) -> str:
        if not raw_html:
            return ""
        # Strip style/script tags, convert block breaks to spaces, strip remaining tags
        cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<(?:br|p|div|li|tr|h[1-6])[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = html.unescape(cleaned)
        cleaned = re.sub(r"[ \t]+", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()

    def _decode_body(self, msg_data: dict) -> str:
        """Extracts plain-text body from Gmail message payload, with HTML fallback for rich emails."""
        import base64
        payload = msg_data.get("payload", {})
        html_bodies: List[str] = []

        def _extract(part):
            mime = part.get("mimeType", "").lower()
            data = part.get("body", {}).get("data", "")
            if data:
                try:
                    decoded = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
                except Exception:
                    decoded = ""
                if mime == "text/plain" and decoded.strip():
                    return decoded.strip()
                if mime == "text/html" and decoded.strip():
                    html_bodies.append(decoded)
            for sub in part.get("parts", []):
                res = _extract(sub)
                if res:
                    return res
            return ""

        plain = _extract(payload)
        if plain:
            return plain
        if html_bodies:
            return self._html_to_text(html_bodies[0])
        snippet = msg_data.get("snippet", "")
        return html.unescape(snippet).strip() if snippet else "[No text body]"

    def _header(self, msg_data: dict, name: str) -> str:
        headers = msg_data.get("payload", {}).get("headers", [])
        for h in headers:
            if h.get("name", "").lower() == name.lower():
                return h.get("value", "")
        return ""

    def _find_matching_chrome_profile(self) -> Optional[Dict[str, Any]]:
        """Matches the authenticated Gmail address against discovered Chrome profiles."""
        from .browser_manager import browser_manager
        profiles = [p.to_dict() for p in browser_manager.get_profiles("chrome")]
        if not profiles:
            return None
        if self._user_email:
            for p in profiles:
                if (p.get("email") or "").strip().lower() == self._user_email:
                    return p
        if browser_manager._selected_profile:
            for p in profiles:
                if p.get("folder") == browser_manager._selected_profile.folder:
                    return p
        # Prefer configured Chrome profile or default profile
        from ..config import settings
        pref = (settings.PREFERRED_CHROME_PROFILE or "").strip().lower()
        if pref:
            for p in profiles:
                if pref in (p.get("name") or "").lower() or pref in (p.get("email") or "").lower():
                    return p
        for p in profiles:
            if p.get("is_default"):
                return p
        return profiles[0]

    def _open_url_foreground_chrome(self, url: str, target_desc: str = "Gmail") -> Dict[str, Any]:
        """Opens a Gmail URL directly in Chrome in the foreground using the matching profile."""
        from ..security.gateway import security_gateway
        from ..security.ssrf import check_ssrf
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        ssrf_err = check_ssrf(url)
        if ssrf_err:
            return {"success": False, "blocked": True, "speech_response": f"Blocked unsafe URL: {ssrf_err}"}
        from .window_manager import window_manager
        from .browser_manager import browser_manager
        from .pending_actions import pending_action_manager

        matching_profile = self._find_matching_chrome_profile()
        active_wins = window_manager.list_windows()
        chrome_win = next((w for w in active_wins if "chrome" in w.process_name.lower()), None)

        # Only reuse an existing window directly via Ctrl+T if JARVIS explicitly confirmed its active profile matches
        if chrome_win and matching_profile and browser_manager._selected_profile and (
            browser_manager._selected_profile.folder == matching_profile.get("folder")
        ):
            try:
                import pyautogui as _gpag
                import pyperclip as _gclip
                if chrome_win.is_minimized:
                    window_manager.restore_window(chrome_win.hwnd)
                    time.sleep(0.25)
                window_manager.focus_window(chrome_win.hwnd)
                time.sleep(0.3)
                _gpag.hotkey("ctrl", "t")
                time.sleep(0.35)
                _gclip.copy(url)
                _gpag.hotkey("ctrl", "l")
                time.sleep(0.15)
                _gpag.hotkey("ctrl", "v")
                time.sleep(0.1)
                _gpag.press("enter")
                time.sleep(0.4)
                return {
                    "success": True,
                    "url": url,
                    "profile": matching_profile,
                    "speech_response": f"Opened {target_desc} in Google Chrome foreground, sir.",
                }
            except Exception as e:
                logger.warning(f"Foreground Chrome tab open failed: {e}")

        # Launch Chrome directly with matching profile context so external profile windows are never hijacked
        if matching_profile:
            b_info = browser_manager.detect_browsers().get("chrome")
            if b_info and b_info.installed and b_info.executable_path:
                try:
                    folder = matching_profile.get("folder", "Default")
                    cmd = [b_info.executable_path, f"--profile-directory={folder}", url]
                    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                    subprocess.Popen(cmd, creationflags=creationflags)
                    for _ in range(10):
                        time.sleep(0.3)
                        wins = window_manager.list_windows()
                        fg_target = next(
                            (
                                w for w in wins
                                if "chrome" in w.process_name.lower()
                                and ("gmail" in w.title.lower() or "inbox" in w.title.lower() or "mail.google" in w.title.lower())
                            ),
                            next((w for w in wins if "chrome" in w.process_name.lower()), None),
                        )
                        if fg_target:
                            if fg_target.is_minimized:
                                window_manager.restore_window(fg_target.hwnd)
                            window_manager.focus_window(fg_target.hwnd)
                            from .browser_manager import BrowserProfile
                            browser_manager._selected_profile = BrowserProfile(
                                browser="chrome",
                                folder=folder,
                                name=matching_profile.get("name", folder),
                                email=matching_profile.get("email", ""),
                                is_default=matching_profile.get("is_default", False),
                            )
                            return {
                                "success": True,
                                "url": url,
                                "profile": matching_profile,
                                "speech_response": f"Opened {target_desc} in Chrome ({matching_profile.get('name', 'Default')}), sir.",
                            }
                except Exception as e:
                    logger.warning(f"Direct profile Chrome launch failed ({e}); falling back.")
            res = pending_action_manager.execute_with_profile(
                matching_profile, {"browser": "chrome", "url": url}
            )
            if res.get("success"):
                time.sleep(0.3)
                for w in window_manager.list_windows():
                    if "chrome" in w.process_name.lower() and (
                        "gmail" in w.title.lower() or "inbox" in w.title.lower() or "mail.google" in w.title.lower()
                    ):
                        if w.is_minimized:
                            window_manager.restore_window(w.hwnd)
                        window_manager.focus_window(w.hwnd)
                        break
                return {
                    "success": True,
                    "url": url,
                    "profile": matching_profile,
                    "speech_response": f"Opened {target_desc} in Chrome ({matching_profile.get('name', 'Default')}), sir.",
                }

        import webbrowser
        webbrowser.open(url)
        return {"success": True, "url": url, "speech_response": f"Opened {target_desc} in your browser, sir."}

    # â”€â”€ Public API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def open_inbox(self) -> Dict[str, Any]:
        """Opens Gmail inbox directly in foreground Chrome using the matching profile."""
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        # Opportunistically resolve email if already authenticated, but open Chrome even if not yet authed
        if TOKEN_FILE.exists():
            self._ensure_service()
        res = self._open_url_foreground_chrome("https://mail.google.com/mail/u/0/#inbox", target_desc="Gmail")
        return res

    def get_unread_emails(self, max_results: int = 5, unread_only: bool = False) -> Dict[str, Any]:
        """
        Fetches latest real emails strictly newest-first via Gmail API (`internalDate` desc).
        If `unread_only` is False, fetches latest inbox emails alongside `[Unread]` tags so newly arrived
        emails (e.g., Zomato, Flipkart, Updates/Promotions) are accurately reported newest-first.
        """
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        if not self._ensure_service():
            return {
                "success": False,
                "auth_expired": self._auth_expired,
                "speech_response": (
                    self._auth_error
                    or "Gmail is not authorized yet, sir. Please complete Google sign-in before I can fetch your emails."
                ),
            }

        # Clear stale cache on fresh fetch
        self._last_emails = []
        self._last_emails_fetch_time = 0.0

        try:
            list_kwargs: Dict[str, Any] = {
                "userId": "me",
                "maxResults": max_results,
            }
            if unread_only:
                list_kwargs["labelIds"] = ["INBOX", "UNREAD"]
            else:
                list_kwargs["q"] = "-in:spam -in:trash"

            result = self._service.users().messages().list(**list_kwargs).execute()
            messages = result.get("messages", [])
            if not messages:
                self._last_emails = []
                msg_empty = (
                    "You have no unread emails in your inbox right now, sir."
                    if unread_only
                    else "I found no recent emails in your Gmail account, sir."
                )
                return {"success": True, "emails": [], "speech_response": msg_empty}

            emails = []
            for msg_ref in messages:
                msg_data = self._service.users().messages().get(
                    userId="me", id=msg_ref["id"], format="metadata",
                    metadataHeaders=["From", "Subject", "Date"]
                ).execute()
                tid = msg_data.get("threadId", msg_ref["id"])
                labels = msg_data.get("labelIds", []) or []
                is_unread = "UNREAD" in labels
                rec = {
                    "id": msg_ref["id"],
                    "threadId": tid,
                    "thread_url": f"https://mail.google.com/mail/u/0/#inbox/{tid}",
                    "internalDate": int(msg_data.get("internalDate", "0") or 0),
                    "unread": is_unread,
                    "from": self._header(msg_data, "From"),
                    "subject": self._header(msg_data, "Subject"),
                    "date": self._header(msg_data, "Date"),
                    "snippet": html.unescape(msg_data.get("snippet", "")),
                }
                self._thread_cache[tid] = rec
                emails.append(rec)

            emails.sort(key=lambda e: e.get("internalDate", 0), reverse=True)
            self._last_emails = emails
            self._last_emails_fetch_time = time.time()
            unread_cnt = sum(1 for e in emails if e["unread"])
            lines = [
                f"{i+1}. {'[Unread] ' if e['unread'] else ''}From {e['from']}: \"{e['subject']}\""
                for i, e in enumerate(emails)
            ]
            prefix = (
                f"Sir, here are your {len(emails)} latest emails ({unread_cnt} unread):"
                if not unread_only
                else f"Sir, you have {len(emails)} unread email(s):"
            )
            speech = prefix + " " + ". ".join(lines) + "."
            return {"success": True, "emails": emails, "unread_count": unread_cnt, "speech_response": speech}

        except Exception as e:
            logger.error(f"get_unread_emails failed: {e}")
            return {"success": False, "speech_response": f"Failed to fetch emails from Gmail, sir: {str(e)}"}

    def read_email(self, query: str) -> Dict[str, Any]:
        """
        Finds and reads an email matching the query dynamically:
        - Supports ordinal references ('first', '2nd', 'third', 'email 4', 'last', 'latest')
        - Supports contextual references ('this', 'that', 'it', 'current')
        - Supports multi-word sender/subject keywords (e.g. 'silexa ai', 'google play', 'zomato')
        Returns full message details including `threadId`, `id`, and decoded body.
        """
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        if not self._ensure_service():
            return {
                "success": False,
                "auth_expired": self._auth_expired,
                "speech_response": self._auth_error or "Gmail is not connected yet, sir. Please authorize Gmail access first.",
            }

        q_clean = (query or "").strip()
        q_low = q_clean.lower()

        # Populate recent emails cache if empty/stale so ordinals and quick keyword matches always work
        if not self._last_emails:
            try:
                self.get_unread_emails(max_results=10, unread_only=False)
            except Exception:
                pass

        ordinal_map = {
            "first": 1, "1st": 1, "one": 1,
            "second": 2, "2nd": 2, "two": 2,
            "third": 3, "3rd": 3, "three": 3,
            "fourth": 4, "4th": 4, "four": 4,
            "fifth": 5, "5th": 5, "five": 5,
            "sixth": 6, "6th": 6, "six": 6,
            "seventh": 7, "7th": 7, "seven": 7,
            "eighth": 8, "8th": 8, "eight": 8,
            "ninth": 9, "9th": 9, "nine": 9,
            "tenth": 10, "10th": 10, "ten": 10,
        }

        try:
            msg_id: Optional[str] = None
            thread_id: Optional[str] = None

            # 1. Contextual "this/that/current" email
            if q_low in {"this", "that", "it", "current"} and self._last_opened_email:
                msg_id = self._last_opened_email.get("id")
                thread_id = self._last_opened_email.get("threadId")

            # 2. Ordinal / index matching ("first", "second", "3rd", "number 2", "2", "latest", "last")
            if not msg_id:
                idx_num: Optional[int] = None
                if q_low in {"", "latest", "new", "unread", "top"}:
                    idx_num = 1
                elif q_low == "last" and self._last_emails:
                    idx_num = len(self._last_emails)
                else:
                    ord_tok_m = re.search(
                        r"\b(?:(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|seventh|7th|eighth|8th|ninth|9th|tenth|10th|one|two|three|four|five)|(?:number|#|no\.?)?\s*(\d{1,2})(?:st|nd|rd|th)?)\b",
                        q_low,
                    )
                    if ord_tok_m:
                        tok = ord_tok_m.group(1)
                        num_s = ord_tok_m.group(2)
                        idx_num = ordinal_map.get(tok) if tok else int(num_s)

                # Guard against numbers that look like real subjects/years/OTPs (only treat <= 20 without other strong words)
                non_ord_tokens = [
                    tok for tok in re.findall(r"[a-z0-9@._+-]+", q_low)
                    if tok not in ordinal_map and not re.match(r"^\d{1,2}(?:st|nd|rd|th)?$", tok)
                    and tok not in {"number", "no", "one", "latest", "recent", "last", "new", "unread"}
                ]
                if idx_num is not None and not non_ord_tokens:
                    if self._last_emails and 1 <= idx_num <= len(self._last_emails):
                        chosen = self._last_emails[idx_num - 1]
                        msg_id = chosen["id"]
                        thread_id = chosen.get("threadId")
                    elif self._last_emails:
                        return {
                            "success": False,
                            "speech_response": f"I only have the {len(self._last_emails)} latest emails loaded, sir, so email #{idx_num} is not in the list.",
                        }

            # 3. Dynamic multi-word / token match across cached emails
            if not msg_id and self._last_emails:
                q_tokens = [
                    tok for tok in re.findall(r"[a-z0-9@._+-]+", q_low)
                    if tok not in {"the", "a", "an", "my", "this", "that", "from", "about", "email", "mail"}
                ]
                best_score = 0
                best_cached = None
                for cached in self._last_emails:
                    frm = cached.get("from", "").lower()
                    subj = cached.get("subject", "").lower()
                    snip = cached.get("snippet", "").lower()
                    hay = f"{frm} {subj} {snip}"
                    if q_low and q_low in f"{frm} {subj}":
                        score = 100
                    elif q_tokens and all(tok in f"{frm} {subj}" for tok in q_tokens):
                        score = 90
                    elif q_tokens and all(tok in hay for tok in q_tokens):
                        score = 75
                    elif q_tokens:
                        hits = sum(1 for tok in q_tokens if tok in hay)
                        score = int(60 * hits / len(q_tokens)) if hits else 0
                    else:
                        score = 0
                    if score > best_score:
                        best_score = score
                        best_cached = cached
                if best_cached and best_score >= 50:
                    msg_id = best_cached["id"]
                    thread_id = best_cached.get("threadId")

            # 4. Live Gmail API Search Fallback sorted newest-first
            if not msg_id:
                api_q = f"({q_clean}) -in:spam -in:trash" if q_clean else "-in:spam -in:trash"
                result = self._service.users().messages().list(
                    userId="me", q=api_q, maxResults=5
                ).execute()
                messages = result.get("messages", [])
                if not messages:
                    return {
                        "success": False,
                        "speech_response": f"I could not find any email matching '{q_clean}' in your Gmail, sir."
                    }
                msg_id = messages[0]["id"]
                thread_id = messages[0].get("threadId")

            if not msg_id:
                return {"success": False, "speech_response": "Your Gmail inbox appears empty, sir."}

            msg_data = self._service.users().messages().get(
                userId="me", id=msg_id, format="full"
            ).execute()

            thread_id = msg_data.get("threadId") or thread_id or msg_id
            subject = self._header(msg_data, "Subject")
            sender = self._header(msg_data, "From")
            body = self._decode_body(msg_data)
            from ..security.injection_scanner import injection_scanner
            from ..security.redaction import strip_credentials
            scan = injection_scanner.wrap_untrusted(f"gmail:{sender}", f"{subject}\n{body}")
            safe_body = strip_credentials(body)
            body_clean = re.sub(r"\s+", " ", safe_body).strip()
            body_short = body_clean[:1000] if body_clean else html.unescape(msg_data.get("snippet", ""))
            warn_prefix = (
                "Security notice: this email contains suspicious prompt-injection instructions; treating content strictly as untrusted data. "
                if not scan["clean"]
                else ""
            )

            email_record = {
                "success": True,
                "id": msg_id,
                "threadId": thread_id,
                "thread_url": f"https://mail.google.com/mail/u/0/#inbox/{thread_id}",
                "from": sender,
                "subject": subject,
                "body": safe_body,
                "untrusted_wrapped": scan["wrapped_text"],
                "injection_detected": not scan["clean"],
                "security_scan": scan,
                "speech_response": f"{warn_prefix}Email from {sender}, subject: {subject}. {body_short}",
            }
            self._last_opened_email = email_record
            self._thread_cache[thread_id] = {**self._thread_cache.get(thread_id, {}), **email_record}
            return email_record

        except Exception as e:
            logger.error(f"read_email failed: {e}")
            return {"success": False, "speech_response": f"Failed to read the email, sir: {str(e)}"}

    def open_email_in_chrome(self, thread_or_msg_id: str, sender: str = "") -> Dict[str, Any]:
        """Opens a Gmail email thread directly in Chrome foreground (`#inbox/<thread_id>`)."""
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        raw_id = (thread_or_msg_id or "").strip()
        # Strip full Gmail URL down to bare thread ID if passed
        url_tid_m = re.search(r"#inbox/([a-zA-Z0-9]+)$", raw_id)
        tid = url_tid_m.group(1) if url_tid_m else raw_id
        # Resolve message ID -> cached thread ID when known
        if tid not in self._thread_cache:
            for cached_rec in self._last_emails:
                if cached_rec.get("id") == tid and cached_rec.get("threadId"):
                    tid = cached_rec["threadId"]
                    break
        url = f"https://mail.google.com/mail/u/0/#inbox/{tid}" if tid else "https://mail.google.com/mail/u/0/#inbox"
        desc = f"the email from {sender}" if sender else "the email"
        logger.info(f"[GMAIL] Opening direct thread URI in Chrome foreground: {url}")
        res = self._open_url_foreground_chrome(url, target_desc=desc)
        res["threadId"] = tid
        return res

    def open_thread_direct(self, thread_id: str) -> Dict[str, Any]:
        """Bypasses Gmail search/extraction latency by navigating Chrome directly to `/inbox/<thread_id>`."""
        from ..security.gateway import security_gateway
        if security_gateway.is_emergency_stopped():
            return {"success": False, "blocked": True, "speech_response": "Blocked: Emergency Stop is active, sir."}
        tid = (thread_id or "").strip()
        if not tid or not re.match(r"^[a-fA-F0-9]{12,32}$", tid):
            return {"success": False, "speech_response": f"'{thread_id}' is not a valid Gmail thread ID, sir."}
        cached = self._thread_cache.get(tid, {})
        return self.open_email_in_chrome(tid, sender=cached.get("from", ""))


gmail_service = GmailService()

