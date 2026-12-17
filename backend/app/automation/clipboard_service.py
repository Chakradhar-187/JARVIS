"""
JARVIS Clipboard Service
Safe reading and writing of Windows system clipboard with full unicode support.
"""

from . import desktop_init
import pyperclip

class ClipboardService:
    def get_text(self) -> str:
        try:
            return pyperclip.paste() or ""
        except Exception:
            return ""

    def set_text(self, text: str) -> bool:
        try:
            pyperclip.copy(text)
            return True
        except Exception:
            return False

    def clear(self) -> bool:
        return self.set_text("")

clipboard_service = ClipboardService()
