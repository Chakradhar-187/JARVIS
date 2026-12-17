import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.automation.window_manager import window_manager
from app.automation.windows_ui_automation import windows_ui_automation

def test():
    wins = window_manager.list_windows()
    print(f"Total visible windows: {len(wins)}")
    for w in wins[:8]:
        print(f"  - [{w.hwnd}] '{w.title}' (Process: {w.process_name}, Min: {w.is_minimized}, Max: {w.is_maximized}, Active: {w.is_active})")
    
    active = window_manager.get_active_window()
    print("\nActive Window:", active.title if active else "None")
    
    if wins:
        target = wins[0]
        print(f"\nTesting UI inspection on window: '{target.title}'")
        res = windows_ui_automation.inspect_window(target.hwnd, max_depth=2)
        print(f"  Inspection result: total_elements={res.get('total_elements')}, success={res.get('success')}")

if __name__ == "__main__":
    test()
