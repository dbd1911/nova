"""Global hotkeys.

On Windows this uses RegisterHotKey, which Windows delivers as messages. It can't be dropped the
way low-level keyboard hooks are when the app is busy. Elsewhere it falls back to pynput.
"""
from __future__ import annotations

import ctypes
import re
import sys
import threading
from typing import Callable

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT,
        "win": MOD_WIN, "cmd": MOD_WIN, "super": MOD_WIN}
VKS = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
       "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
       "page_up": 0x21, "page_down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
       "pause": 0x13, "scroll_lock": 0x91, "print_screen": 0x2C,
       "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC,
       ".": 0xBE, "/": 0xBF, "\\": 0xDC}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'<ctrl>+<alt>+<space>' or 'ctrl+alt+x' -> (modifiers, virtual key)."""
    mods, vk = 0, None
    for raw in spec.split("+"):
        p = raw.strip().strip("<>").lower()
        if not p:
            continue
        if p in MODS:
            mods |= MODS[p]
        elif p in VKS:
            vk = VKS[p]
        elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", p):
            vk = 0x70 + int(p[1:]) - 1
        elif len(p) == 1 and p.isalnum():
            vk = ord(p.upper())
        else:
            raise ValueError(f"Unknown key {raw!r} in hotkey {spec!r}")
    if vk is None:
        raise ValueError(f"Hotkey {spec!r} has no main key")
    return mods, vk


class WinHotkeys(threading.Thread):
    """Registers each action's first free key combination, trying alternatives if one is taken."""

    def __init__(self, actions: list, on_error: Callable[[str], None]):
        super().__init__(daemon=True, name="hotkeys")
        self.actions = actions           # [(name, [spec, fallback, ...], callback)]
        self.on_error = on_error
        self.tid = 0
        self.chosen: dict[str, str] = {}
        self.ready = threading.Event()

    def run(self):
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        self.tid = kernel32.GetCurrentThreadId()
        callbacks = {}
        hid = 0
        for name, specs, cb in self.actions:
            for spec in specs:
                try:
                    mods, vk = parse_hotkey(spec)
                except ValueError as e:
                    self.on_error(str(e))
                    continue
                hid += 1
                if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                    callbacks[hid] = cb
                    self.chosen[name] = spec
                    break
            if name not in self.chosen:
                self.on_error(f"No free hotkey for {name}: {', '.join(specs)} are all taken by other apps.")
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                try:
                    callbacks[msg.wParam]()
                except Exception as e:
                    self.on_error(f"Hotkey handler failed: {e}")
        for i in callbacks:
            user32.UnregisterHotKey(None, i)

    def stop(self):
        if self.tid:
            ctypes.windll.user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)


def start_hotkeys(actions: list, on_error: Callable[[str], None]):
    """actions: [(name, [preferred spec, fallbacks...], callback)]. Returns (handle, {name: spec used})."""
    if sys.platform == "win32":
        hk = WinHotkeys(actions, on_error)
        hk.start()
        hk.ready.wait(2.0)
        return hk, dict(hk.chosen)
    try:
        from pynput import keyboard
        chosen = {name: specs[0] for name, specs, _ in actions}
        hk = keyboard.GlobalHotKeys({specs[0]: cb for _, specs, cb in actions})
        hk.daemon = True
        hk.start()
        return hk, chosen
    except Exception as e:
        on_error(f"Global hotkeys unavailable: {e}")
        return None, {}
