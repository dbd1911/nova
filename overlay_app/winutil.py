"""Small Win32 helpers (no-ops on other platforms so the code can be tested elsewhere)."""
from __future__ import annotations

import ctypes
import sys

IS_WIN = sys.platform == "win32"

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WDA_NONE = 0x0
WDA_EXCLUDEFROMCAPTURE = 0x11
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

if IS_WIN:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]


def enable_dpi_awareness() -> None:
    """Use physical pixels everywhere so screenshots and clicks line up on scaled displays."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def set_no_activate(hwnd: int, on: bool) -> None:
    """Clicking a no-activate window doesn't steal keyboard focus from the app the agent is driving."""
    if not IS_WIN or not hwnd:
        return
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style = (style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) if on else (style & ~WS_EX_NOACTIVATE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)


WDA_MONITOR = 0x1
last_capture_error = 0


def exclude_from_capture(hwnd: int) -> bool:
    """Keep the window out of screenshots.

    Tries to remove it entirely (Windows 10 2004+). If that's refused, falls back to having it
    show as a plain dark box in screenshots, which is still far better than hiding and re-showing
    it (blinking) for every screenshot. Returns True if either worked.
    """
    global last_capture_error
    if not IS_WIN or not hwnd:
        return False
    if user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return True
    last_capture_error = ctypes.get_last_error()
    if user32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR):
        return True
    last_capture_error = ctypes.get_last_error()
    return False


def get_foreground() -> int:
    if not IS_WIN:
        return 0
    return user32.GetForegroundWindow() or 0


def set_foreground(hwnd: int) -> None:
    if IS_WIN and hwnd:
        user32.SetForegroundWindow(hwnd)


def hide_window(hwnd: int) -> None:
    if IS_WIN and hwnd:
        user32.ShowWindow(hwnd, SW_HIDE)


def show_window_noactivate(hwnd: int) -> None:
    if IS_WIN and hwnd:
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)


def is_visible(hwnd: int) -> bool:
    return bool(IS_WIN and hwnd and user32.IsWindowVisible(hwnd))


def window_rect(hwnd: int):
    """(left, top, right, bottom) in physical pixels, or None."""
    if not IS_WIN or not hwnd:
        return None
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right, r.bottom)


MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
WHEEL_DELTA = 120


def wheel(notches: int, horizontal: bool = False) -> None:
    """Scroll by whole wheel notches. Positive = up (or right when horizontal)."""
    if not IS_WIN:
        return
    flag = MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL
    data = ctypes.c_uint32(notches * WHEEL_DELTA & 0xFFFFFFFF).value
    user32.mouse_event(flag, 0, 0, data, 0)
