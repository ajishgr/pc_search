"""System-wide hotkey (RegisterHotKey) delivered through a Qt native event filter."""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

WM_HOTKEY = 0x0312
MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8, "meta": 0x8}
NAMED = {"space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
         "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
         "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}


def parse_hotkey(spec):
    """'Ctrl+Alt+Space' -> (modifiers, virtual_key). Raises ValueError."""
    mods, key = 0, None
    for part in [p.strip().lower() for p in spec.split("+") if p.strip()]:
        if part in MODS:
            mods |= MODS[part]
        elif part in NAMED:
            key = NAMED[part]
        elif len(part) == 1 and part.isalnum():
            key = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            key = 0x6F + int(part[1:])
        else:
            raise ValueError(f"unknown key '{part}'")
    if key is None or not mods:
        raise ValueError("a hotkey needs at least one modifier (Ctrl/Alt/Shift/Win) and one key")
    return mods, key


class HotkeyManager(QAbstractNativeEventFilter):
    HOTKEY_ID = 0x5749  # arbitrary

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.registered = False
        QCoreApplication.instance().installNativeEventFilter(self)

    def register(self, spec):
        """Returns an error string, or '' on success. Empty spec just unregisters."""
        self.unregister()
        if not spec.strip():
            return ""
        try:
            mods, vk = parse_hotkey(spec)
        except ValueError as e:
            return str(e)
        if not ctypes.windll.user32.RegisterHotKey(None, self.HOTKEY_ID, mods | 0x4000, vk):
            return f"'{spec}' is already used by another program"
        self.registered = True
        return ""

    def unregister(self):
        if self.registered:
            ctypes.windll.user32.UnregisterHotKey(None, self.HOTKEY_ID)
            self.registered = False

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG" and self.registered:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                self.callback()
                return True, 0
        return False, 0
