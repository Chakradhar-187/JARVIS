"""
Phase 19: Secure Telegram Integration for JARVIS and ULTRON.

Adapts OpenUltron's `src/ultron/channels/telegram.py` lifecycle-lock, allowlist,
and voice-reply patterns (Apache License 2.0) into a zero-dependency pure-`httpx`
long-polling bridge requiring no public server, port forwarding, or paid hosting.
"""

from .telegram_bridge import SecureTelegramBridge, telegram_bridge

__all__ = ["SecureTelegramBridge", "telegram_bridge"]
