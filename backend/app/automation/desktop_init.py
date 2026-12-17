"""
JARVIS Desktop Session Initialization
Binds the active Python thread to the Windows interactive default desktop
BEFORE any COM or GUI automation hooks are initialized.
"""

import sys
import ctypes

_initialized = False

def init_desktop():
    global _initialized
    if _initialized:
        return
    if sys.platform != "win32":
        _initialized = True
        return

    try:
        user32 = ctypes.windll.user32
        h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
        if h_desk:
            user32.SetThreadDesktop(h_desk)
        _initialized = True
    except Exception as e:
        _initialized = True

init_desktop()
