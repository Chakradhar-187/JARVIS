import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from app.automation.clipboard_service import clipboard_service
from app.automation.screenshot_service import screenshot_service
from app.automation.input_controller import input_controller

def test():
    # 1. Clipboard
    test_str = "JARVIS Automation Active — Telugu: జార్విస్"
    clipboard_service.set_text(test_str)
    read_back = clipboard_service.get_text()
    assert "జార్విస్" in read_back
    print("Clipboard test passed with Telugu unicode!")

    # 2. Screenshot
    snap = screenshot_service.capture()
    assert snap["success"]
    print(f"Screenshot test passed! Resolution: {snap['width']}x{snap['height']}, bytes: {snap['size_bytes']}")

    # 3. Mouse position query
    import pyautogui
    p = pyautogui.position()
    print(f"Mouse position query passed: ({p.x}, {p.y})")

if __name__ == "__main__":
    test()
