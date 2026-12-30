"""
Phase 19 Secure Long-Polling Telegram Bridge for JARVIS & ULTRON.

Security contract (fail-closed):
  - Pure outbound `httpx` long polling (`getUpdates`): NO public server, port forwarding, or paid hosting.
  - Strict dual-ID pairing: `from_user.id == paired_user_id` AND `chat.id == paired_chat_id`
    AND `chat.type == "private"` (ALL groups, supergroups, channels, bots, and strangers rejected!).
  - Persistent duplicate `update_id` ring + `MAX_MESSAGE_AGE_SEC = 120` expiry guard.
  - `remote_control_enabled` defaults to `False` until explicitly turned on locally.
  - Sensitive/destructive actions ALWAYS require local approval on the laptop HUD (never remote).
  - Never sends credentials, private files, or unapproved screenshots over Telegram (`strip_credentials()`).
  - Preserves Emergency Stop, SecurityGateway, both identities (JARVIS/ULTRON), Phase 16 voices,
    EN/Telugu/Tenglish voice notes, and offline resilience (pauses cleanly when offline, auto-resumes online).
  - Thread-safe `_lifecycle_lock` adapted from OpenUltron `src/ultron/channels/telegram.py` (Apache-2.0).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import psutil

from ..config import settings
from ..security.audit import audit_logger
from ..security.gateway import security_gateway
from ..security.redaction import strip_credentials
from ..security.types import SecurityEventType

logger = logging.getLogger("jarvis.phase19.telegram")
# Prevent httpx/httpcore INFO logs from ever printing https://api.telegram.org/bot<TOKEN>/... URLs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_TOKEN_RE = re.compile(r"^\d{6,14}:[A-Za-z0-9_-]{30,}$")


def normalize_bot_token(raw: str) -> str:
    """Strip whitespace, CR/LF, wrapping quotes, and accidental leading 'bot' before '<id>:<secret>'."""
    tok = (raw or "").strip()
    if len(tok) >= 2 and ((tok[0] == tok[-1] == '"') or (tok[0] == tok[-1] == "'")):
        tok = tok[1:-1].strip()
    tok = re.sub(r"[\r\n\t ]+", "", tok)
    tok = re.sub(r"^bot(?=\d+:)", "", tok, flags=re.IGNORECASE)
    return tok


def diagnose_bot_token_format(token: str) -> Tuple[bool, str]:
    """Validate Telegram BotFather token format without ever exposing token content."""
    norm = normalize_bot_token(token)
    if not norm:
        return False, "No Telegram bot token entered."
    if ":" not in norm:
        return (
            False,
            f"Invalid format (length {len(norm)}, missing ':'). BotFather tokens look like <digits>:<secret> — a missing ':' causes HTTP 404.",
        )
    parts = norm.split(":")
    if len(parts) != 2:
        return False, "Invalid format (multiple ':' characters detected)."
    bot_id, secret = parts
    if not bot_id.isdigit() or not (6 <= len(bot_id) <= 14):
        return False, "Invalid bot ID prefix before ':' (expected 6–14 digits from @BotFather)."
    if len(secret) < 30 or not re.fullmatch(r"[A-Za-z0-9_-]+", secret):
        return (
            False,
            f"Invalid secret part after ':' (length {len(secret)}). Copy the entire token from @BotFather to avoid HTTP 404.",
        )
    if not TELEGRAM_TOKEN_RE.fullmatch(norm):
        return False, "Token format did not match @BotFather specification."
    return True, "Token format looks valid."
STATE_PATH = (Path(settings.DATA_DIR) / "phase19_telegram.json").resolve()
MAX_MESSAGE_AGE_SEC = 120
MAX_VOICE_BYTES = 10 * 1024 * 1024  # 10 MB cap
MAX_DEDUP_IDS = 500
MAX_OUTBOUND_CHARS = 3800

# Actions that ALWAYS require local approval or are blocked from Telegram exfiltration
_SENSITIVE_OR_PRIVATE_RE = re.compile(
    r"\b(?:api\s*key|secret|password|token|\.env|credentials?|oauth|private\s+file|"
    r"bank|aadhaar|pan\s+card|credit\s+card|screenshot|capture\s+(?:my\s+)?screen|"
    r"see\s+my\s+screen|show\s+(?:my\s+)?screen|camera|webcam|see\s+me|"
    r"(?:delete|remove|erase)\s+(?:\w+\s+){0,3}(?:file|folder|directory)|format\s+|uninstall|shutdown|restart\s+pc|powershell|cmd\.exe)\b",
    re.IGNORECASE,
)

# Remote Windows task keywords (blocked while remote_control_enabled=False)
_REMOTE_TASK_RE = re.compile(
    r"\b(?:open|launch|start|close|kill|type|write|edit|save|click|press|scroll|drag|"
    r"set\s+volume|increase\s+volume|decrease\s+volume|mute|unmute|"
    r"set\s+brightness|increase\s+brightness|decrease\s+brightness|dim|brighten|"
    r"pause|resume|play|skip|next\s+song|previous\s+song|lock\s+(?:my\s+)?(?:laptop|screen|pc)|"
    r"whatsapp|send\s+(?:a\s+)?message|call|notepad|chrome|calculator|youtube|gmail|email|"
    r"find\s+(?:my\s+)?file|build\s+(?:a\s+)?website)\b",
    re.IGNORECASE,
)

# Safe read-only commands allowed even while remote_control_enabled=False
_SAFE_READONLY_RE = re.compile(
    r"^(?:/start|/help|/status|/identity|/stop|what\s+time|tell\s+me\s+the\s+time|"
    r"what(?:'s|\s+is)\s+today'?s?\s+date|date|status|health|voice\s+id\s+status|check\s+(?:my\s+)?(?:volume|brightness)|"
    r"how\s+loud|switch\s+to\s+(?:jarvis|ultron)|activate\s+(?:jarvis|ultron)|(?:jarvis|ultron)\s+mode|"
    r"emergency\s+stop|halt\s+all)",
    re.IGNORECASE,
)


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class SecureTelegramBridge:
    """Thread-safe, paired-only Telegram Bot API long-polling bridge."""

    def __init__(self, *, state_path: Optional[Path] = None) -> None:
        self._lifecycle_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._state_path = (state_path or STATE_PATH).resolve()
        self._poll_lock_path = self._state_path.with_suffix(".poll.lock")
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._paused_offline = False
        self._last_poll_at: float = 0.0
        self._last_reply_at: float = 0.0
        self._last_error: Optional[str] = None
        self._stats = {
            "accepted": 0,
            "rejected_unauthorized": 0,
            "rejected_group": 0,
            "rejected_duplicate": 0,
            "rejected_expired": 0,
            "rejected_remote_disabled": 0,
            "rejected_sensitive": 0,
            "voice_notes_processed": 0,
            "voice_replies_sent": 0,
        }
        # Persisted state
        self._enabled: bool = False
        self._paired_user_id: Optional[int] = None
        self._paired_chat_id: Optional[int] = None
        self._remote_control_enabled: bool = False
        self._reply_with_voice: bool = True
        self._last_update_id: int = 0
        self._processed_ids: List[int] = []
        self._history: List[Dict[str, str]] = []
        # Test hook for mocked outbound calls without contacting api.telegram.org
        self._transport_fn: Optional[Callable[[str, str, Dict[str, Any]], Dict[str, Any]]] = None
        self._load_state()

    def _load_state(self) -> None:
        try:
            if self._state_path.exists():
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                self._enabled = bool(raw.get("enabled", False))
                uid = raw.get("paired_user_id")
                cid = raw.get("paired_chat_id")
                self._paired_user_id = int(uid) if uid is not None else None
                self._paired_chat_id = int(cid) if cid is not None else None
                self._remote_control_enabled = bool(raw.get("remote_control_enabled", False))
                self._reply_with_voice = bool(raw.get("reply_with_voice", True))
                self._last_update_id = int(raw.get("last_update_id", 0))
                self._processed_ids = [int(x) for x in (raw.get("processed_update_ids") or [])][-MAX_DEDUP_IDS:]
        except Exception as exc:
            logger.debug("Telegram state load skipped: %s", exc)
        # Auto-seed pairing from backend/.env ONLY for default runtime instance (not isolated temp tests)
        if self._state_path == STATE_PATH:
            env_uid = (getattr(settings, "TELEGRAM_USER_ID", "") or os.getenv("TELEGRAM_USER_ID", "")).strip()
            env_cid = (getattr(settings, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
            if self._paired_user_id is None and env_uid.isdigit():
                self._paired_user_id = int(env_uid)
            if self._paired_chat_id is None and env_cid.isdigit():
                self._paired_chat_id = int(env_cid)

    def _save_state(self) -> None:
        with self._state_lock:
            _atomic_write_json(
                self._state_path,
                {
                    "enabled": self._enabled,
                    "paired_user_id": self._paired_user_id,
                    "paired_chat_id": self._paired_chat_id,
                    "remote_control_enabled": self._remote_control_enabled,
                    "reply_with_voice": self._reply_with_voice,
                    "last_update_id": self._last_update_id,
                    "processed_update_ids": self._processed_ids[-MAX_DEDUP_IDS:],
                },
            )

    @property
    def bot_token(self) -> str:
        raw = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", "")
        return normalize_bot_token(raw)

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token)

    @property
    def is_paired(self) -> bool:
        with self._state_lock:
            return self._paired_user_id is not None and self._paired_chat_id is not None

    def _is_online(self) -> bool:
        try:
            from ..phase16.connectivity import connectivity_monitor

            return bool(connectivity_monitor.is_online())
        except Exception:
            return True

    def configure_pairing(
        self,
        *,
        user_id: Optional[int] = None,
        chat_id: Optional[int] = None,
        enabled: Optional[bool] = None,
        remote_control_enabled: Optional[bool] = None,
        reply_with_voice: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._state_lock:
            if user_id is not None:
                self._paired_user_id = int(user_id)
            if chat_id is not None:
                self._paired_chat_id = int(chat_id)
            if enabled is not None:
                self._enabled = bool(enabled)
            if remote_control_enabled is not None:
                self._remote_control_enabled = bool(remote_control_enabled)
            if reply_with_voice is not None:
                self._reply_with_voice = bool(reply_with_voice)
            self._save_state()
        return self.get_status()

    def clear_pairing(self) -> Dict[str, Any]:
        with self._state_lock:
            self._paired_user_id = None
            self._paired_chat_id = None
            self._enabled = False
            self._remote_control_enabled = False
            self._save_state()
        self.stop()
        return self.get_status()

    def save_bot_token(self, token: str) -> Dict[str, Any]:
        """Persist bot token strictly in backend/.env without logging or echoing it."""
        from ..phase18.free_providers import _update_env_file

        clean = normalize_bot_token(token)
        _update_env_file({"TELEGRAM_BOT_TOKEN": clean if clean else None})
        if clean:
            os.environ["TELEGRAM_BOT_TOKEN"] = clean
            setattr(settings, "TELEGRAM_BOT_TOKEN", clean)
        else:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            setattr(settings, "TELEGRAM_BOT_TOKEN", "")
        return self.get_status()

    # ------------------------------------------------------------------
    # Safe Outbound Bot API Helpers (token never logged!)
    # ------------------------------------------------------------------

    def _api_call(self, method: str, payload: Dict[str, Any], *, timeout: float = 15.0) -> Dict[str, Any]:
        if self._transport_fn is not None:
            return self._transport_fn(method, "", payload)
        if not self._is_online():
            raise RuntimeError("Offline mode active: Telegram API paused.")
        tok = self.bot_token
        if not tok:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")
        url = f"{TELEGRAM_API_BASE}/bot{tok}/{method}"
        try:
            with httpx.Client(timeout=timeout) as client:
                r = client.post(url, json=payload)
            if r.status_code >= 400:
                raise RuntimeError(f"Telegram API {method} returned HTTP {r.status_code}")
            return r.json()
        except Exception as exc:
            # Redact token if ever present in exception text
            msg = str(exc).replace(tok, "[REDACTED_TG_TOKEN]")
            raise RuntimeError(msg) from None

    def _download_voice_bytes(self, file_id: str) -> Tuple[bytes, str]:
        if not self._is_online():
            raise RuntimeError("Offline mode active: cannot download Telegram voice note.")
        tok = self.bot_token
        if not tok:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")
        info = self._api_call("getFile", {"file_id": file_id}, timeout=12.0)
        res = info.get("result") or {}
        f_path = str(res.get("file_path") or "")
        f_size = int(res.get("file_size") or 0)
        if not f_path:
            raise RuntimeError("Telegram getFile returned no file_path.")
        if f_size > MAX_VOICE_BYTES:
            raise RuntimeError("Telegram voice note exceeds 10 MB safety cap.")
        dl_url = f"{TELEGRAM_API_BASE}/file/bot{tok}/{f_path}"
        with httpx.Client(timeout=20.0) as client:
            r = client.get(dl_url)
            r.raise_for_status()
            raw = r.content
        if len(raw) > MAX_VOICE_BYTES:
            raise RuntimeError("Telegram voice note exceeds 10 MB safety cap.")
        mime = "audio/ogg" if f_path.endswith(".ogg") or f_path.endswith(".oga") else "audio/mpeg"
        return raw, mime

    def _send_text(self, chat_id: int, text: str) -> bool:
        safe = strip_credentials(text or "")[:MAX_OUTBOUND_CHARS]
        if not safe.strip():
            return False
        try:
            self._api_call("sendMessage", {"chat_id": int(chat_id), "text": safe})
            self._last_reply_at = time.time()
            return True
        except Exception as exc:
            self._last_error = str(exc)[:160]
            logger.warning("[PHASE19:TG] sendMessage failed: %s", self._last_error)
            return False

    def _send_audio_bytes(self, chat_id: int, audio_bytes: bytes, *, fmt: str = "mp3", caption: str = "") -> bool:
        if not audio_bytes:
            return False
        if self._transport_fn is not None:
            self._transport_fn("sendAudio", fmt, {"chat_id": int(chat_id), "size": len(audio_bytes), "caption": caption[:120]})
            with self._state_lock:
                self._stats["voice_replies_sent"] += 1
            return True
        if not self._is_online():
            return False
        tok = self.bot_token
        if not tok:
            return False
        url = f"{TELEGRAM_API_BASE}/bot{tok}/sendAudio"
        ext = "wav" if fmt == "wav" else "mp3"
        mime = "audio/wav" if ext == "wav" else "audio/mpeg"
        try:
            with httpx.Client(timeout=25.0) as client:
                r = client.post(
                    url,
                    data={"chat_id": str(int(chat_id)), "caption": strip_credentials(caption)[:180]},
                    files={"audio": (f"reply.{ext}", audio_bytes, mime)},
                )
            if r.status_code == 200:
                self._last_reply_at = time.time()
                with self._state_lock:
                    self._stats["voice_replies_sent"] += 1
                return True
            logger.warning("[PHASE19:TG] sendAudio returned HTTP %d", r.status_code)
        except Exception as exc:
            logger.warning("[PHASE19:TG] sendAudio failed: %s", str(exc).replace(tok, "[REDACTED_TG_TOKEN]"))
        return False

    # ------------------------------------------------------------------
    # Strict Security Validation & Inbound Processing
    # ------------------------------------------------------------------

    def validate_update(self, update: Dict[str, Any], *, now_ts: Optional[float] = None) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Validate pairing, private chat, bot check, duplicate update_id, and message expiry."""
        now = time.time() if now_ts is None else float(now_ts)
        uid = int(update.get("update_id") or 0)
        msg = update.get("message") or update.get("edited_message")
        if not isinstance(msg, dict):
            return False, "no_message", None

        with self._state_lock:
            if uid > 0 and (uid in self._processed_ids or (self._last_update_id > 0 and uid <= self._last_update_id)):
                self._stats["rejected_duplicate"] += 1
                return False, "duplicate_update", msg

        msg_date = float(msg.get("date") or 0)
        if msg_date > 0 and abs(now - msg_date) > MAX_MESSAGE_AGE_SEC:
            with self._state_lock:
                self._stats["rejected_expired"] += 1
            return False, "expired_message", msg

        chat = msg.get("chat") or {}
        chat_type = str(chat.get("type") or "").lower()
        if chat_type != "private":
            with self._state_lock:
                self._stats["rejected_group"] += 1
            self._audit_block("group_rejected", f"chat_type={chat_type} chat_id={chat.get('id')}")
            return False, "group_rejected", msg

        sender = msg.get("from") or {}
        if sender.get("is_bot"):
            with self._state_lock:
                self._stats["rejected_unauthorized"] += 1
            return False, "bot_sender_rejected", msg

        sender_id = sender.get("id")
        chat_id = chat.get("id")
        with self._state_lock:
            exp_u = self._paired_user_id
            exp_c = self._paired_chat_id
        if exp_u is None or exp_c is None:
            with self._state_lock:
                self._stats["rejected_unauthorized"] += 1
            self._audit_block("unpaired_rejected", f"sender={sender_id} chat={chat_id}")
            return False, "not_paired", msg
        if int(sender_id or -1) != int(exp_u) or int(chat_id or -1) != int(exp_c):
            with self._state_lock:
                self._stats["rejected_unauthorized"] += 1
            self._audit_block("unauthorized_user", f"sender={sender_id} chat={chat_id}")
            return False, "unauthorized_user", msg

        return True, "ok", msg

    def _mark_processed(self, update_id: int) -> None:
        if update_id <= 0:
            return
        with self._state_lock:
            if update_id not in self._processed_ids:
                self._processed_ids.append(update_id)
                self._processed_ids = self._processed_ids[-MAX_DEDUP_IDS:]
            if update_id > self._last_update_id:
                self._last_update_id = update_id
            self._save_state()

    @staticmethod
    def _audit_block(action: str, detail: str) -> None:
        try:
            audit_logger.log_event(
                SecurityEventType.TOOL_BLOCKED,
                source="telegram_bridge",
                action=action,
                status="blocked",
                content_preview=strip_credentials(detail)[:200],
                action_taken="telegram_rejected",
            )
        except Exception:
            pass

    def _authorize_text_command(self, text: str) -> Tuple[bool, str]:
        """Enforce Emergency Stop, sensitive-leak block, and optional remote_control_enabled gate."""
        low = (text or "").strip().lower()
        # Safety kill-switch always permitted for paired owner
        if any(k in low for k in ("emergency stop", "/stop", "halt all")):
            return True, "estop"
        if security_gateway.is_emergency_stopped():
            return False, "Blocked: Emergency Stop is active locally on your laptop. Reset it on the HUD to resume."
        if _SENSITIVE_OR_PRIVATE_RE.search(low):
            with self._state_lock:
                self._stats["rejected_sensitive"] += 1
            self._audit_block("sensitive_remote_blocked", f"cmd={low[:80]}")
            return False, "Blocked for security: sensitive files, credentials, screen/camera data, and destructive actions require direct local access & approval on your laptop."
        if _SAFE_READONLY_RE.search(low):
            return True, "safe_readonly"
        if _REMOTE_TASK_RE.search(low) and not self._remote_control_enabled:
            with self._state_lock:
                self._stats["rejected_remote_disabled"] += 1
            self._audit_block("remote_control_disabled", f"cmd={low[:80]}")
            return False, "Remote Windows computer control is currently disabled. Enable it locally on your laptop (POST /api/phase19/telegram/remote-control) to allow remote desktop tasks."
        return True, "chat_or_allowed"

    async def process_update_async(
        self,
        update: Dict[str, Any],
        *,
        now_ts: Optional[float] = None,
        voice_audio_override: Optional[Tuple[bytes, str]] = None,
        send_reply: bool = True,
    ) -> Dict[str, Any]:
        """Validate, route through unified JARVIS/ULTRON pipeline, and reply cleanly."""
        ok, reason, msg = self.validate_update(update, now_ts=now_ts)
        uid = int(update.get("update_id") or 0)
        if not ok or msg is None:
            # Advance getUpdates offset past expired or rejected updates so polling never stalls on old backlog messages.
            if uid > 0 and reason in (
                "expired_message",
                "group_rejected",
                "unauthorized_user",
                "bot_sender_rejected",
                "no_message",
            ):
                self._mark_processed(uid)
            return {"accepted": False, "reason": reason, "update_id": uid}

        # Mark processed immediately so crashes/retries cannot double-execute a command
        self._mark_processed(uid)
        chat_id = int((msg.get("chat") or {})["id"])
        is_voice_in = bool(msg.get("voice") or msg.get("audio") or voice_audio_override is not None)
        text = str(msg.get("text") or msg.get("caption") or "").strip()

        if is_voice_in:
            try:
                if voice_audio_override is not None:
                    v_bytes, v_mime = voice_audio_override
                else:
                    v_meta = msg.get("voice") or msg.get("audio") or {}
                    v_bytes, v_mime = await asyncio.to_thread(self._download_voice_bytes, str(v_meta.get("file_id") or ""))
                from ..services.speech_service import speech_service

                stt = await speech_service.transcribe_audio(v_bytes, v_mime, language="en", prefer_fast_stt=True)
                text = str(stt.get("text") or "").strip()
                with self._state_lock:
                    self._stats["voice_notes_processed"] += 1
                if not text:
                    reply = "I could not transcribe that voice note cleanly. Please try again."
                    if send_reply:
                        await asyncio.to_thread(self._send_text, chat_id, reply)
                    return {"accepted": True, "voice_in": True, "reply": reply, "reason": "empty_stt"}
            except Exception as exc:
                reply = f"Voice note processing failed: {str(exc)[:140]}"
                if send_reply:
                    await asyncio.to_thread(self._send_text, chat_id, reply)
                return {"accepted": True, "voice_in": True, "reply": reply, "reason": "stt_error"}

        if not text:
            return {"accepted": False, "reason": "empty_text", "update_id": uid}

        with self._state_lock:
            self._stats["accepted"] += 1

        # Built-in Telegram commands
        tl = text.lower().strip()
        if tl in ("/start", "/help"):
            from ..phase16.identity import identity_manager

            ident = identity_manager.get_display_name()
            reply = (
                f"{ident} Telegram bridge online.\n"
                f"Remote PC control: {'ENABLED' if self._remote_control_enabled else 'DISABLED (local opt-in)'}.\n"
                "Send English text or voice notes. Use /status, /identity, or /stop (Emergency Stop)."
            )
            if send_reply:
                await asyncio.to_thread(self._send_text, chat_id, reply)
            return {"accepted": True, "command": tl, "reply": reply}

        if tl == "/status":
            from ..phase16.identity import identity_manager

            st_id = identity_manager.get_status()
            reply = (
                f"Identity: {st_id['display_name']} | Internet: {'ONLINE' if st_id['internet_online'] else 'OFFLINE'} | "
                f"Orb: {st_id['orb_color'].upper()} | Remote control: {'ON' if self._remote_control_enabled else 'OFF'} | "
                f"E-STOP: {'ACTIVE' if security_gateway.is_emergency_stopped() else 'CLEAR'}"
            )
            if send_reply:
                await asyncio.to_thread(self._send_text, chat_id, reply)
            return {"accepted": True, "command": "/status", "reply": reply}

        if tl == "/identity":
            from ..phase16.identity import identity_manager

            reply = f"Active identity: {identity_manager.get_display_name()} (shared backend, switch anytime with 'switch to ultron' or 'switch to jarvis')."
            if send_reply:
                await asyncio.to_thread(self._send_text, chat_id, reply)
            return {"accepted": True, "command": "/identity", "reply": reply}

        if tl in ("/stop", "emergency stop", "halt all"):
            security_gateway.emergency_stop(source="telegram_owner")
            reply = "Emergency Stop engaged immediately across desktop, browser, and agents. Reset it locally on your HUD when ready."
            if send_reply:
                await asyncio.to_thread(self._send_text, chat_id, reply)
            return {"accepted": True, "command": "emergency_stop", "reply": reply}

        # Policy gate before touching pipeline
        allowed, gate_reason = self._authorize_text_command(text)
        if not allowed:
            if send_reply:
                await asyncio.to_thread(self._send_text, chat_id, gate_reason)
            return {"accepted": True, "blocked": True, "reason": gate_reason, "reply": gate_reason}

        # Route through shared Phase 12 unified intelligence pipeline (both identities + memory + 5-provider router!)
        from ..phase12.unified_pipeline import run_unified_chat_sync

        res = await run_unified_chat_sync(
            text,
            history=list(self._history[-8:]),
            provider="auto",
            source="telegram_owner",
        )
        raw_reply = str(res.get("response") or "Done.")
        reply = strip_credentials(raw_reply)
        with self._state_lock:
            self._history.append({"role": "user", "content": text})
            self._history.append({"role": "assistant", "content": reply})
            self._history = self._history[-16:]

        # Send text reply + matching Phase 16 voice reply when incoming message was a voice note
        if send_reply:
            await asyncio.to_thread(self._send_text, chat_id, reply)
            if is_voice_in and self._reply_with_voice:
                try:
                    from ..phase16.voice_engine import dual_voice_engine

                    synth = await dual_voice_engine.synthesize(reply[:450], purpose="response")
                    if synth.audio_bytes:
                        await asyncio.to_thread(self._send_audio_bytes, chat_id, synth.audio_bytes, fmt=synth.fmt, caption=reply[:120])
                except Exception as exc:
                    logger.debug("[PHASE19:TG] Voice reply skipped: %s", exc)

        return {
            "accepted": True,
            "voice_in": is_voice_in,
            "text_in": text,
            "reply": reply,
            "provider": res.get("provider"),
            "blocked": bool(res.get("blocked")),
        }

    # ------------------------------------------------------------------
    # Long-Polling Lifecycle (Thread-safe, pauses cleanly offline)
    # ------------------------------------------------------------------

    def _acquire_poll_lock(self) -> Tuple[bool, str]:
        """Prevent duplicate Telegram getUpdates pollers across multiple backend processes."""
        try:
            if self._poll_lock_path.exists():
                raw = json.loads(self._poll_lock_path.read_text(encoding="utf-8"))
                old_pid = int(raw.get("pid") or 0)
                if old_pid > 0 and old_pid != os.getpid() and psutil.pid_exists(old_pid):
                    try:
                        proc_name = psutil.Process(old_pid).name().lower()
                    except Exception:
                        proc_name = "python"
                    if "python" in proc_name or "uvicorn" in proc_name or "jarvis" in proc_name:
                        return False, f"Another backend process (PID {old_pid}) owns Telegram polling."
            _atomic_write_json(self._poll_lock_path, {"pid": os.getpid(), "started_at": time.time()})
            return True, "ok"
        except Exception as exc:
            return True, f"lock_warn:{exc}"

    def _release_poll_lock(self) -> None:
        try:
            if self._poll_lock_path.exists():
                raw = json.loads(self._poll_lock_path.read_text(encoding="utf-8"))
                if int(raw.get("pid") or 0) == os.getpid():
                    self._poll_lock_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _poll_loop(self) -> None:
        logger.info("[PHASE19:TG] Long-polling worker started (paired=%s, remote_control=%s).", self.is_paired, self._remote_control_enabled)
        try:
            while not self._stop_event.is_set():
                if not self._is_online():
                    self._paused_offline = True
                    self._stop_event.wait(3.0)
                    continue
                if self._paused_offline:
                    self._paused_offline = False
                    logger.info("[PHASE19:TG] Internet restored — resuming long polling cleanly.")
                if not self.bot_token or not self.is_paired:
                    self._stop_event.wait(3.0)
                    continue
                try:
                    offset = self._last_update_id + 1 if self._last_update_id > 0 else 0
                    data = self._api_call(
                        "getUpdates",
                        {"offset": offset, "timeout": 15, "allowed_updates": ["message"]},
                        timeout=22.0,
                    )
                    self._last_poll_at = time.time()
                    self._last_error = None
                    for upd in data.get("result") or []:
                        if self._stop_event.is_set():
                            break
                        try:
                            asyncio.run(self.process_update_async(upd, send_reply=True))
                        except Exception as exc:
                            logger.warning("[PHASE19:TG] Update handling error: %s", strip_credentials(str(exc))[:160])
                except Exception as exc:
                    self._last_error = strip_credentials(str(exc))[:160]
                    logger.debug("[PHASE19:TG] Poll retry: %s", self._last_error)
                    self._stop_event.wait(4.0)
        finally:
            self._running = False
            self._release_poll_lock()
            logger.info("[PHASE19:TG] Long-polling worker stopped cleanly.")

    def start(self) -> Dict[str, Any]:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return self.get_status()
            if not self.is_configured or not self.is_paired:
                return {**self.get_status(), "error": "Configure TELEGRAM_BOT_TOKEN and pair user_id/chat_id first."}
            ok_lock, lock_msg = self._acquire_poll_lock()
            if not ok_lock:
                self._last_error = lock_msg
                return {**self.get_status(), "error": lock_msg}
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(target=self._poll_loop, name="jarvis-p19-telegram", daemon=True)
            self._thread.start()
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lifecycle_lock:
            self._stop_event.set()
            self._running = False
            t = self._thread
            self._thread = None
        if t and t.is_alive():
            t.join(timeout=3.0)
        self._release_poll_lock()
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            return {
                "token_configured": self.is_configured,
                "enabled": self._enabled,
                "paired": self.is_paired,
                "paired_user_id_set": self._paired_user_id is not None,
                "paired_chat_id_set": self._paired_chat_id is not None,
                "remote_control_enabled": self._remote_control_enabled,
                "reply_with_voice": self._reply_with_voice,
                "polling_running": bool(self._thread is not None and self._thread.is_alive()),
                "paused_offline": self._paused_offline,
                "transport": "long_polling_getUpdates",
                "public_server_required": False,
                "last_poll_at": self._last_poll_at,
                "last_reply_at": self._last_reply_at,
                "last_update_id": self._last_update_id,
                "last_error": self._last_error,
                "stats": dict(self._stats),
            }


telegram_bridge = SecureTelegramBridge()
