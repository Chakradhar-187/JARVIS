"""
Secure local CLI helper to add optional free NVIDIA Nemotron & OpenRouter API keys.

Uses masked getpass input (nothing echoed on screen or pasted into chat), writes
atomically to `backend/.env`, never prints keys, and optionally verifies live
free-tier connectivity.

Usage:
    python configure_phase18_keys.py
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.phase18.free_providers import configure_free_keys, nvidia_provider, openrouter_provider


def main() -> int:
    print("=== JARVIS Phase 18 — Secure Free API Key Setup ===")
    print("Keys are stored ONLY locally in backend/.env (zero echo, never logged).")
    print("Leave blank and press Enter to skip any provider.\n")

    nv = getpass.getpass("NVIDIA Build Free API Key (nvapi-..., optional): ").strip()
    orr = getpass.getpass("OpenRouter Free API Key (sk-or-v1-..., optional): ").strip()

    res = configure_free_keys(
        nvidia_api_key=nv if nv else None,
        openrouter_api_key=orr if orr else None,
    )
    print("\nSaved locally:")
    print(f"  NVIDIA_API_KEY configured     : {res['nvidia_configured']} (model={res['nvidia_default_model']})")
    print(f"  OPENROUTER_API_KEY configured : {res['openrouter_configured']} (model={res['openrouter_default_model']})")
    print(f"  Free-only billing firewall    : {res['free_only_enforced']}")

    for label, prov in (("NVIDIA Nemotron", nvidia_provider), ("OpenRouter Free", openrouter_provider)):
        if prov.is_available:
            print(f"\nTesting live free ping -> {label}...")
            try:
                ans = prov.generate_sync("Reply with exactly: OK", max_tokens=16, temperature=0.0, timeout_sec=20.0)
                print(f"  OK | model={prov.last_usage.get('model')} | latency={prov.last_usage.get('latency_ms')}ms | reply={ans[:24]!r}")
            except Exception as exc:
                msg = type(exc).__name__ if prov.api_key in str(exc) else str(exc)[:140]
                print(f"  FAILED: {msg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
