import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.automation.browser_manager import browser_manager

def test():
    browsers = browser_manager.detect_browsers()
    print("Detected browsers:")
    for b_id, b in browsers.items():
        print(f"  - {b.name} (Installed: {b.installed}, Channel: {b.channel}, Profiles: {len(b.profiles)})")
        for p in b.profiles[:3]:
            print(f"      * {p.name} ({p.email}) [folder: {p.folder}]")
            
    # Test profile selection requirement when opening without profile query
    res = browser_manager.open_browser_window(browser="chrome")
    print("\nOpen Chrome without profile selection:")
    print("Status:", res.get("status"))
    print("Requires selection:", res.get("status") == "AWAITING_PROFILE_SELECTION")
    print("Prompt message:", res.get("message")[:200] + "...")

if __name__ == "__main__":
    test()
