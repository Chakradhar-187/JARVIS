"""
Secure local CLI helper to configure your free Telegram bot for JARVIS & ULTRON.

Step-by-step @BotFather setup:
  1. Open Telegram -> search @BotFather -> send /newbot
  2. Choose a display name (e.g. "My JARVIS") and a username ending in "bot"
  3. Copy the HTTP API token BotFather sends you
  4. Get your numeric Telegram User ID from @userinfobot (private chat only!)
  5. Run this script locally — token input is masked (never echoed or sent to chat):

         python configure_phase19_telegram.py
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.phase19.telegram_bridge import telegram_bridge


def main() -> int:
    print("=== JARVIS / ULTRON Phase 19 — Secure Telegram Bot Setup ===")
    print("Uses outbound long polling (no public server, port forwarding, or paid hosting).")
    print("Bot token is hidden during input and stored ONLY locally in backend/.env.\n")

    tok = getpass.getpass("Telegram BotFather Token (leave blank to keep existing): ").strip()
    if tok:
        telegram_bridge.save_bot_token(tok)
        print("  Saved TELEGRAM_BOT_TOKEN securely (value hidden).")

    raw_uid = input("Your numeric Telegram User ID (from @userinfobot): ").strip()
    raw_cid = input("Your private Chat ID (usually same as User ID): ").strip() or raw_uid
    if raw_uid.isdigit() and raw_cid.isdigit():
        telegram_bridge.configure_pairing(
            user_id=int(raw_uid),
            chat_id=int(raw_cid),
            enabled=True,
            remote_control_enabled=False,  # Safe default: disabled until explicitly enabled locally
            reply_with_voice=True,
        )
        print("  Paired cleanly! Remote Windows computer control remains DISABLED by default.")
    else:
        print("  Skipped pairing (enter numeric IDs when ready).")

    st = telegram_bridge.get_status()
    print(f"\nStatus: token_configured={st['token_configured']} paired={st['paired']} remote_control={st['remote_control_enabled']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
