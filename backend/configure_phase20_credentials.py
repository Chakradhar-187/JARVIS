"""
Phase 20 Secure Local GUI Credential Configuration Dialog (PyQt6).

Replaces terminal `getpass` (which blocks clipboard paste on some Windows terminals)
with a dark-themed PyQt6 dialog supporting:
  - Password-masked secret fields (EchoMode.Password)
  - Full Ctrl+V, Shift+Insert, right-click Paste context menu, and one-click Paste buttons
  - Blank-to-preserve: never pre-fills or overwrites existing credentials when left blank
  - Atomic save strictly to backend/.env (zero secret printing or logging)
  - Pre-save Telegram BotFather token format check (prevents missing-':' HTTP 404 errors)
  - Live Telegram `getMe` verification with HTTP 404 / 401 / network diagnostics

Usage:
    python configure_phase20_credentials.py
    python configure_phase20_credentials.py --self-test
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import httpx

# Guarantee httpx / httpcore never log URLs containing a Telegram bot token
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.phase18.free_providers import _update_env_file, nvidia_provider, openrouter_provider
from app.phase19.telegram_bridge import (
    TELEGRAM_API_BASE,
    diagnose_bot_token_format,
    normalize_bot_token,
    telegram_bridge,
)

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _read_env_map(env_path: Optional[Path] = None) -> Dict[str, str]:
    path = (env_path or settings.ENV_PATH).resolve()
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def _verify_telegram_getme(token: str, *, timeout: float = 12.0) -> Tuple[bool, Optional[int], str]:
    """Call Telegram Bot API getMe without ever logging or returning the bot token."""
    norm = normalize_bot_token(token)
    ok_fmt, fmt_msg = diagnose_bot_token_format(norm)
    if not ok_fmt:
        return False, None, fmt_msg
    url = f"{TELEGRAM_API_BASE}/bot{norm}/getMe"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(url)
        status = int(resp.status_code)
        if status == 200:
            body = resp.json()
            if body.get("ok"):
                res = body.get("result") or {}
                uname = str(res.get("username") or "unknown")
                return True, 200, f"Verified LIVE: @{uname}"
            return False, 200, "Telegram API returned ok=false."
        if status == 404:
            return (
                False,
                404,
                "HTTP 404 Not Found: Telegram does not recognize this bot token. "
                "Verify you copied the full token from @BotFather (digits:secret), with no missing characters or revoked bot.",
            )
        if status == 401:
            return (
                False,
                401,
                "HTTP 401 Unauthorized: Bot token was rejected or revoked in @BotFather. Issue a new token and retry.",
            )
        return False, status, f"Telegram getMe returned HTTP {status}."
    except Exception as exc:
        err_name = type(exc).__name__
        return False, None, f"Network/verification error ({err_name}). Check internet connection and retry."


class SecurePasswordEdit(QLineEdit):
    """Masked QLineEdit supporting Ctrl+V, Shift+Insert, and right-click Paste (Copy/Cut disabled)."""

    def __init__(self, placeholder: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setEchoMode(QLineEdit.EchoMode.Password)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(False)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)

    def paste_sanitized(self) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        text = cb.text()
        if text:
            # Strip trailing/internal line breaks from copied keys without logging content
            cleaned = text.replace("\r", "").replace("\n", "").strip()
            self.setText(cleaned)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #0f172a; color: #e2e8f0; border: 1px solid #334155; }"
            "QMenu::item:selected { background-color: #1e40af; }"
            "QMenu::item:disabled { color: #64748b; }"
        )
        act_copy = QAction("Copy (disabled for secrets)", menu)
        act_copy.setEnabled(False)
        act_cut = QAction("Cut (disabled for secrets)", menu)
        act_cut.setEnabled(False)
        act_paste = QAction("Paste", menu)
        act_paste.triggered.connect(self.paste_sanitized)
        act_sel = QAction("Select All", menu)
        act_sel.triggered.connect(self.selectAll)
        act_clear = QAction("Clear", menu)
        act_clear.triggered.connect(self.clear)
        menu.addAction(act_paste)
        menu.addSeparator()
        menu.addAction(act_copy)
        menu.addAction(act_cut)
        menu.addSeparator()
        menu.addAction(act_sel)
        menu.addAction(act_clear)
        menu.exec(event.globalPos())

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        # Intercept Ctrl+V / Shift+Insert to sanitize newlines from Windows clipboard cleanly
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and event.key() == Qt.Key.Key_V:
            self.paste_sanitized()
            return
        if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and event.key() == Qt.Key.Key_Insert:
            self.paste_sanitized()
            return
        super().keyPressEvent(event)


class TelegramVerifyWorker(QThread):
    finished_verify = pyqtSignal(bool, object, str)

    def __init__(self, token: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._token = token

    def run(self) -> None:
        ok, status, msg = _verify_telegram_getme(self._token)
        self.finished_verify.emit(ok, status, msg)


class Phase20CredentialDialog(QDialog):
    def __init__(
        self,
        *,
        env_path: Optional[Path] = None,
        verify_live: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._env_path = (env_path or settings.ENV_PATH).resolve()
        self._verify_live = verify_live
        self._worker: Optional[TelegramVerifyWorker] = None
        self.last_result: Dict[str, Any] = {
            "saved": False,
            "telegram_verified": False,
            "telegram_http_status": None,
            "telegram_bot_username": None,
        }

        self.setWindowTitle("JARVIS & ULTRON — Phase 20 Secure Credentials")
        self.setMinimumWidth(610)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self._apply_theme()
        self._build_ui()
        self._refresh_status_badges()

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QDialog { background-color: #0b1120; color: #e2e8f0; font-family: 'Segoe UI', Arial, sans-serif; }
            QLabel { color: #cbd5e1; font-size: 12px; }
            QLabel#Title { color: #38bdf8; font-size: 17px; font-weight: 700; }
            QLabel#Sub { color: #94a3b8; font-size: 11px; }
            QLabel#SecHead { color: #7dd3fc; font-size: 12px; font-weight: 700; margin-top: 6px; }
            QLabel#BadgeOk { color: #4ade80; font-size: 11px; }
            QLabel#BadgeWarn { color: #fbbf24; font-size: 11px; }
            QLabel#BadgeErr { color: #f87171; font-size: 11px; }
            QLineEdit {
                background-color: #0f172a;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 5px;
                padding: 7px 9px;
                font-size: 12px;
            }
            QLineEdit:focus { border: 1px solid #38bdf8; }
            QPushButton {
                background-color: #1e293b;
                color: #e2e8f0;
                border: 1px solid #475569;
                border-radius: 5px;
                padding: 6px 12px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #334155; }
            QPushButton#Primary {
                background-color: #0284c7;
                color: #ffffff;
                border: 1px solid #38bdf8;
                font-weight: 700;
                padding: 8px 18px;
            }
            QPushButton#Primary:hover { background-color: #0369a1; }
            QPushButton#Primary:disabled { background-color: #334155; color: #94a3b8; border-color: #475569; }
            QFrame#Card {
                background-color: #0f172a;
                border: 1px solid #1e293b;
                border-radius: 8px;
            }
            """
        )

    def _make_secret_row(self, title: str, placeholder: str) -> Tuple[SecurePasswordEdit, QLabel, QWidget]:
        wrap = QWidget()
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(3)

        top = QHBoxLayout()
        lbl = QLabel(title)
        lbl.setStyleSheet("font-weight: 600; color: #e2e8f0;")
        badge = QLabel("")
        top.addWidget(lbl)
        top.addStretch()
        top.addWidget(badge)
        v.addLayout(top)

        row = QHBoxLayout()
        edit = SecurePasswordEdit(placeholder=placeholder)
        paste_btn = QPushButton("Paste")
        paste_btn.setFixedWidth(68)
        paste_btn.clicked.connect(edit.paste_sanitized)
        clr_btn = QPushButton("Clear")
        clr_btn.setFixedWidth(56)
        clr_btn.clicked.connect(edit.clear)
        row.addWidget(edit)
        row.addWidget(paste_btn)
        row.addWidget(clr_btn)
        v.addLayout(row)
        return edit, badge, wrap

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        t = QLabel("JARVIS & ULTRON — Secure Local Credential Setup")
        t.setObjectName("Title")
        root.addWidget(t)

        sub = QLabel(
            "All secret fields are password-masked and support Ctrl+V, right-click Paste, and the Paste button. "
            "Leave any field BLANK to keep its current value in backend/.env. Nothing is ever printed or logged."
        )
        sub.setObjectName("Sub")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Telegram Card
        tg_card = QFrame()
        tg_card.setObjectName("Card")
        tg_lay = QVBoxLayout(tg_card)
        tg_lay.setContentsMargins(14, 12, 14, 12)
        tg_lay.setSpacing(8)

        tg_hdr = QLabel("Telegram Bot Configuration (Long Polling — Free)")
        tg_hdr.setObjectName("SecHead")
        tg_lay.addWidget(tg_hdr)

        self.tg_token_edit, self.tg_badge, tg_tok_w = self._make_secret_row(
            "TELEGRAM_BOT_TOKEN (from @BotFather)",
            "Paste full token (<bot_id>:<secret>) — blank keeps existing",
        )
        tg_lay.addWidget(tg_tok_w)

        id_row = QHBoxLayout()
        env = _read_env_map(self._env_path)
        uid_col = QVBoxLayout()
        uid_col.addWidget(QLabel("TELEGRAM_USER_ID"))
        self.tg_uid_edit = QLineEdit(env.get("TELEGRAM_USER_ID") or "")
        uid_col.addWidget(self.tg_uid_edit)
        cid_col = QVBoxLayout()
        cid_col.addWidget(QLabel("TELEGRAM_CHAT_ID (private chat)"))
        self.tg_cid_edit = QLineEdit(env.get("TELEGRAM_CHAT_ID") or self.tg_uid_edit.text().strip() or "")
        cid_col.addWidget(self.tg_cid_edit)
        id_row.addLayout(uid_col)
        id_row.addLayout(cid_col)
        tg_lay.addLayout(id_row)
        root.addWidget(tg_card)

        # Optional Rotation Card
        opt_card = QFrame()
        opt_card.setObjectName("Card")
        opt_lay = QVBoxLayout(opt_card)
        opt_lay.setContentsMargins(14, 10, 14, 12)
        opt_lay.setSpacing(6)

        opt_hdr = QLabel("Optional Key Rotation (Leave Blank to Preserve Existing)")
        opt_hdr.setObjectName("SecHead")
        opt_lay.addWidget(opt_hdr)

        self.nv_edit, self.nv_badge, nv_w = self._make_secret_row(
            "NVIDIA_API_KEY (optional rotation)",
            "Blank = keep existing NVIDIA_API_KEY",
        )
        self.or_edit, self.or_badge, or_w = self._make_secret_row(
            "OPENROUTER_API_KEY (optional rotation)",
            "Blank = keep existing OPENROUTER_API_KEY",
        )
        opt_lay.addWidget(nv_w)
        opt_lay.addWidget(or_w)
        root.addWidget(opt_card)

        # Preserved Existing Credentials Status Card (Booleans ONLY!)
        pres_card = QFrame()
        pres_card.setObjectName("Card")
        pres_lay = QVBoxLayout(pres_card)
        pres_lay.setContentsMargins(14, 10, 14, 10)
        pres_hdr = QLabel("Preserved Existing Credentials (Read-Only Status)")
        pres_hdr.setObjectName("SecHead")
        pres_lay.addWidget(pres_hdr)
        self.preserved_lbl = QLabel("")
        self.preserved_lbl.setWordWrap(True)
        pres_lay.addWidget(self.preserved_lbl)
        root.addWidget(pres_card)

        # Feedback Banner
        self.feedback_lbl = QLabel("Ready. Paste your @BotFather token above and click 'Save & Verify Telegram'.")
        self.feedback_lbl.setWordWrap(True)
        self.feedback_lbl.setStyleSheet(
            "background-color: #172554; color: #bfdbfe; border: 1px solid #1d4ed8; border-radius: 6px; padding: 8px 10px;"
        )
        root.addWidget(self.feedback_lbl)

        # Actions
        btns = QHBoxLayout()
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save & Verify Telegram")
        self.save_btn.setObjectName("Primary")
        self.save_btn.clicked.connect(self._on_save_and_verify)
        btns.addStretch()
        btns.addWidget(self.close_btn)
        btns.addWidget(self.save_btn)
        root.addLayout(btns)

    def _set_badge(self, lbl: QLabel, text: str, obj_name: str) -> None:
        lbl.setText(text)
        lbl.setObjectName(obj_name)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)

    def _set_feedback(self, text: str, level: str = "info") -> None:
        styles = {
            "info": "background-color: #172554; color: #bfdbfe; border: 1px solid #1d4ed8;",
            "ok": "background-color: #052e16; color: #bbf7d0; border: 1px solid #16a34a;",
            "err": "background-color: #450a0a; color: #fecaca; border: 1px solid #dc2626;",
            "warn": "background-color: #451a03; color: #fde68a; border: 1px solid #d97706;",
        }
        self.feedback_lbl.setText(text)
        self.feedback_lbl.setStyleSheet(styles.get(level, styles["info"]) + " border-radius: 6px; padding: 8px 10px;")

    def _refresh_status_badges(self) -> None:
        env = _read_env_map(self._env_path)
        raw_tg = env.get("TELEGRAM_BOT_TOKEN", "")
        if not raw_tg:
            self._set_badge(self.tg_badge, "Not configured", "BadgeWarn")
        else:
            ok_fmt, _ = diagnose_bot_token_format(raw_tg)
            if ok_fmt:
                self._set_badge(self.tg_badge, "Configured (valid format — blank keeps)", "BadgeOk")
            else:
                self._set_badge(self.tg_badge, "Invalid format saved (missing ':' -> HTTP 404)", "BadgeErr")

        self._set_badge(
            self.nv_badge,
            "Configured (blank keeps)" if env.get("NVIDIA_API_KEY") else "Not configured",
            "BadgeOk" if env.get("NVIDIA_API_KEY") else "BadgeWarn",
        )
        self._set_badge(
            self.or_badge,
            "Configured (blank keeps)" if env.get("OPENROUTER_API_KEY") else "Not configured",
            "BadgeOk" if env.get("OPENROUTER_API_KEY") else "BadgeWarn",
        )

        pres_parts = []
        for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "FISH_API_KEY", "FISH_VOICE_ID"):
            mark = "OK" if env.get(k) else "Missing"
            pres_parts.append(f"{k}: {mark}")
        self.preserved_lbl.setText("   |   ".join(pres_parts))

    def _save_to_env(self) -> Tuple[bool, str, str]:
        """Validate inputs and atomically persist only entered changes to backend/.env."""
        env = _read_env_map(self._env_path)
        entered_tg = self.tg_token_edit.text()
        norm_tg = normalize_bot_token(entered_tg) if entered_tg.strip() else ""
        uid = self.tg_uid_edit.text().strip()
        cid = self.tg_cid_edit.text().strip()
        entered_nv = self.nv_edit.text().strip()
        entered_or = self.or_edit.text().strip()

        if uid and not uid.isdigit():
            return False, "TELEGRAM_USER_ID must contain digits only.", ""
        if cid and not cid.isdigit():
            return False, "TELEGRAM_CHAT_ID must contain digits only.", ""

        updates: Dict[str, Optional[str]] = {}
        if norm_tg:
            ok_fmt, fmt_msg = diagnose_bot_token_format(norm_tg)
            if not ok_fmt:
                return False, fmt_msg, ""
            updates["TELEGRAM_BOT_TOKEN"] = norm_tg
            effective_tg = norm_tg
        else:
            effective_tg = normalize_bot_token(env.get("TELEGRAM_BOT_TOKEN", ""))

        if uid:
            updates["TELEGRAM_USER_ID"] = uid
        if cid:
            updates["TELEGRAM_CHAT_ID"] = cid
        if entered_nv:
            updates["NVIDIA_API_KEY"] = entered_nv
        if entered_or:
            updates["OPENROUTER_API_KEY"] = entered_or

        if updates:
            _update_env_file(updates, env_path=self._env_path)
            if self._env_path == settings.ENV_PATH.resolve():
                for k, v in updates.items():
                    if v:
                        os.environ[k] = v
                        setattr(settings, k, v)
                if uid and cid:
                    # Keep polling disabled until live getMe verification succeeds
                    telegram_bridge.configure_pairing(
                        user_id=int(uid),
                        chat_id=int(cid),
                        enabled=False,
                        remote_control_enabled=False,
                        reply_with_voice=True,
                    )

        # Clear masked input boxes right after saving to minimize memory lifetime
        self.tg_token_edit.clear()
        self.nv_edit.clear()
        self.or_edit.clear()
        self.last_result["saved"] = True
        self._refresh_status_badges()
        return True, "Saved to backend/.env (existing blank credentials preserved).", effective_tg

    def _on_save_and_verify(self) -> None:
        ok, msg, effective_tg = self._save_to_env()
        if not ok:
            self._set_feedback(msg, "err")
            return
        if not self._verify_live:
            self._set_feedback(msg, "ok")
            return
        if not effective_tg:
            self._set_feedback(
                "Saved pairing IDs and preserved existing keys. Enter a TELEGRAM_BOT_TOKEN to verify Telegram live.",
                "warn",
            )
            return
        ok_fmt, fmt_msg = diagnose_bot_token_format(effective_tg)
        if not ok_fmt:
            self._set_feedback(f"Cannot verify saved token: {fmt_msg}", "err")
            return

        self.save_btn.setEnabled(False)
        self._set_feedback("Saved securely to backend/.env. Verifying Telegram getMe live...", "info")
        self._worker = TelegramVerifyWorker(effective_tg, self)
        self._worker.finished_verify.connect(self._on_verify_finished)
        self._worker.start()

    def _on_verify_finished(self, ok: bool, status: Any, msg: str) -> None:
        self.save_btn.setEnabled(True)
        self.last_result["telegram_verified"] = bool(ok)
        self.last_result["telegram_http_status"] = status
        if ok:
            uname = msg.split("@", 1)[1].strip() if "@" in msg else "unknown"
            self.last_result["telegram_bot_username"] = uname
            if self._env_path == settings.ENV_PATH.resolve():
                uid = self.tg_uid_edit.text().strip()
                cid = self.tg_cid_edit.text().strip()
                if uid.isdigit() and cid.isdigit():
                    telegram_bridge.configure_pairing(
                        user_id=int(uid),
                        chat_id=int(cid),
                        enabled=True,
                        remote_control_enabled=False,
                        reply_with_voice=True,
                    )
            self._set_feedback(
                f"{msg} | Saved securely to backend/.env. Telegram polling enabled (remote PC control stays OFF by default). "
                "You can close this window now to continue Phase 20.",
                "ok",
            )
            self.close_btn.setText("Done")
        else:
            self._set_feedback(msg, "err")


def _run_self_test() -> int:
    """Offscreen automated verification of masking, Ctrl+V paste, blank-preserve, and 404 format guard."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtCore import QEvent

    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as td:
        tmp_env = Path(td) / ".env"
        tmp_env.write_text(
            "GEMINI_API_KEY=KEEP_GEM_TEST\n"
            "GROQ_API_KEY=KEEP_GROQ_TEST\n"
            "FISH_API_KEY=KEEP_FISH_TEST\n"
            "FISH_VOICE_ID=KEEP_VOICE_TEST\n"
            "NVIDIA_API_KEY=KEEP_NV_TEST\n"
            "OPENROUTER_API_KEY=KEEP_OR_TEST\n"
            "TELEGRAM_BOT_TOKEN=badtokenwithoutcolon123456789012345678901\n"
            "TELEGRAM_USER_ID=1000000001\n"
            "TELEGRAM_CHAT_ID=1000000001\n",
            encoding="utf-8",
        )
        dlg = Phase20CredentialDialog(env_path=tmp_env, verify_live=False)
        assert dlg.tg_token_edit.echoMode() == QLineEdit.EchoMode.Password
        assert dlg.nv_edit.echoMode() == QLineEdit.EchoMode.Password
        assert dlg.or_edit.echoMode() == QLineEdit.EchoMode.Password

        # 1) Invalid colon-less token badge detected
        assert "missing ':'" in dlg.tg_badge.text().lower()

        # 2) Simulated Ctrl+V paste with wrapping quotes + newline + leading 'bot'
        fake_valid = "123456789:AAFakeTestTokenValue_0123456789abcdefXYZ"
        QApplication.clipboard().setText(f'  "bot{fake_valid}\r\n"  ')
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier, "v")
        dlg.tg_token_edit.keyPressEvent(ev)
        assert "AAFakeTestTokenValue" in dlg.tg_token_edit.text()

        # 3) Save & verify blank fields preserve every existing key verbatim
        dlg._on_save_and_verify()
        saved_map = _read_env_map(tmp_env)
        assert saved_map["TELEGRAM_BOT_TOKEN"] == fake_valid, "Normalization failed"
        assert saved_map["GEMINI_API_KEY"] == "KEEP_GEM_TEST"
        assert saved_map["GROQ_API_KEY"] == "KEEP_GROQ_TEST"
        assert saved_map["FISH_API_KEY"] == "KEEP_FISH_TEST"
        assert saved_map["FISH_VOICE_ID"] == "KEEP_VOICE_TEST"
        assert saved_map["NVIDIA_API_KEY"] == "KEEP_NV_TEST"
        assert saved_map["OPENROUTER_API_KEY"] == "KEEP_OR_TEST"
        assert dlg.tg_token_edit.text() == "", "Field should clear after save"

        # 4) Reject malformed paste without ':'
        dlg.tg_token_edit.setText("x" * 41)
        ok, msg, _ = dlg._save_to_env()
        assert not ok and "missing ':'" in msg.lower() and "404" in msg

        # 5) Paste button works identically
        QApplication.clipboard().setText(fake_valid)
        dlg.tg_token_edit.paste_sanitized()
        assert dlg.tg_token_edit.text() == fake_valid

        # 6) Format check catches 41-char colon-less token
        ok_f, reason = diagnose_bot_token_format("a" * 41)
        assert not ok_f and "404" in reason

        # 7) Context menu check (Paste enabled, Copy/Cut disabled)
        menu_actions = []
        orig_exec = QMenu.exec
        def _capture_exec(self_menu, *args, **kwargs):
            for a in self_menu.actions():
                if not a.isSeparator():
                    menu_actions.append((a.text(), a.isEnabled()))
            return None
        QMenu.exec = _capture_exec  # type: ignore[method-assign]
        try:
            from PyQt6.QtCore import QPoint, QPointF
            from PyQt6.QtGui import QContextMenuEvent
            cm_ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
            dlg.tg_token_edit.contextMenuEvent(cm_ev)
        finally:
            QMenu.exec = orig_exec  # type: ignore[method-assign]
        amap = dict(menu_actions)
        assert amap.get("Paste") is True
        assert amap.get("Copy (disabled for secrets)") is False
        assert amap.get("Cut (disabled for secrets)") is False

        dlg.close()

    print("SELF_TEST_OK: masking=Password, ctrl_v=True, right_click_paste=True, copy_cut_disabled=True, blank_preserve=True, 404_format_guard=True, secrets_printed=False")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return _run_self_test()

    app = QApplication.instance() or QApplication(sys.argv)
    dlg = Phase20CredentialDialog(verify_live=True)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    app.exec()

    # Safe non-secret summary ONLY (zero tokens or keys ever printed!)
    env = _read_env_map()
    ok_fmt, _ = diagnose_bot_token_format(env.get("TELEGRAM_BOT_TOKEN", ""))
    res = dlg.last_result
    print("=== Phase 20 Credential Dialog Summary (Zero Secrets Shown) ===")
    print(f"Saved changes            : {res['saved']}")
    print(f"Telegram token format OK : {ok_fmt}")
    print(f"Telegram getMe verified  : {res['telegram_verified']}")
    print(f"Telegram HTTP status     : {res['telegram_http_status']}")
    if res.get("telegram_bot_username"):
        print(f"Telegram bot username    : @{res['telegram_bot_username']}")
    print(f"NVIDIA configured        : {bool(env.get('NVIDIA_API_KEY'))}")
    print(f"OpenRouter configured    : {bool(env.get('OPENROUTER_API_KEY'))}")
    print(f"Gemini preserved         : {bool(env.get('GEMINI_API_KEY'))}")
    print(f"Groq preserved           : {bool(env.get('GROQ_API_KEY'))}")
    print(f"Fish Audio preserved     : {bool(env.get('FISH_API_KEY')) and bool(env.get('FISH_VOICE_ID'))}")
    return 0 if res.get("telegram_verified") else 0


if __name__ == "__main__":
    raise SystemExit(main())
