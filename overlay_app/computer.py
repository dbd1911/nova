"""Screen capture and mouse/keyboard execution shared by every backend.

Actions use the same names and inputs as Claude's computer-use toolset
(left_click, type, key, scroll, zoom, ...), and the Ollama backend is
prompted to emit the same shapes, so both go through Computer.execute().
"""
from __future__ import annotations

import base64
import io
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageDraw

from . import winutil

try:  # imported lazily-tolerant so tests can stub them
    import mss  # type: ignore
except Exception:  # pragma: no cover
    mss = None
try:
    import pyautogui  # type: ignore
except Exception:  # pragma: no cover
    pyautogui = None


class Stopped(Exception):
    """Raised when the user hits the kill switch."""


# ---------------------------------------------------------------- keys

KEY_ALIASES = {
    "return": "enter", "enter": "enter", "kp_enter": "enter",
    "super": "win", "super_l": "win", "super_r": "winright", "win": "win", "windows": "win",
    "meta": "win", "cmd": "win", "command": "win", "start": "win",
    "escape": "esc", "esc": "esc",
    "backspace": "backspace", "back_space": "backspace",
    "delete": "delete", "del": "delete",
    "page_up": "pageup", "prior": "pageup", "pgup": "pageup", "pageup": "pageup",
    "page_down": "pagedown", "next": "pagedown", "pgdn": "pagedown", "pagedown": "pagedown",
    "control": "ctrl", "ctrl": "ctrl", "control_l": "ctrl", "control_r": "ctrlright", "ctl": "ctrl",
    "alt": "alt", "alt_l": "alt", "alt_r": "altright", "option": "alt",
    "shift": "shift", "shift_l": "shift", "shift_r": "shiftright",
    "caps_lock": "capslock", "capslock": "capslock", "num_lock": "numlock",
    "print": "printscreen", "print_screen": "printscreen", "printscreen": "printscreen",
    "space": "space", "spacebar": "space", "tab": "tab", "home": "home", "end": "end",
    "insert": "insert", "menu": "apps", "apps": "apps",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "minus": "-", "plus": "+", "equal": "=", "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'", "grave": "`",
    "bracketleft": "[", "bracketright": "]",
    "volumeup": "volumeup", "volumedown": "volumedown", "volumemute": "volumemute",
    "xf86audioraisevolume": "volumeup", "xf86audiolowervolume": "volumedown",
    "xf86audiomute": "volumemute", "xf86audioplay": "playpause", "xf86audionext": "nexttrack",
    "xf86audioprev": "prevtrack",
}


def _valid_keys() -> set:
    if pyautogui is not None:
        return set(pyautogui.KEYBOARD_KEYS)
    return set()


def normalize_key(name: str) -> str:
    k = name.strip()
    if len(k) == 1:
        return k.lower() if k.isalpha() else k
    low = k.lower()
    if low in KEY_ALIASES:
        return KEY_ALIASES[low]
    if re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", low):
        return low
    valid = _valid_keys()
    if not valid or low in valid:
        return low
    raise ValueError(f"Unknown key: {name!r}")


def parse_key_sequence(text: str) -> list[list[str]]:
    """'ctrl+shift+t' -> [['ctrl','shift','t']]; 'ctrl+a Delete' -> [['ctrl','a'], ['delete']]."""
    combos = []
    for combo in text.split():
        if combo == "+":
            parts = ["+"]
        elif combo.endswith("++"):
            parts = combo[:-2].split("+") + ["+"]
        else:
            parts = [p for p in combo.split("+") if p != ""]
        if parts:
            combos.append([normalize_key(p) for p in parts])
    if not combos:
        raise ValueError("Empty key text")
    return combos


# ---------------------------------------------------------------- screen

@dataclass
class Frame:
    png: bytes          # encoded image bytes (PNG or JPEG, see media_type)
    width: int          # screenshot size the model sees
    height: int
    origin: tuple       # monitor top-left in physical pixels
    scale_x: float      # screenshot px per physical px
    scale_y: float
    media_type: str = "image/png"

    @property
    def b64(self) -> str:
        return base64.b64encode(self.png).decode("ascii")


def fit_size(w: int, h: int, max_long_edge: int, max_pixels: Optional[int] = None,
             multiple: Optional[int] = None) -> tuple[int, int]:
    s = min(1.0, max_long_edge / max(w, h))
    if max_pixels:
        s = min(s, math.sqrt(max_pixels / (w * h)))
    nw, nh = max(1, int(w * s)), max(1, int(h * s))
    if multiple:
        nw = max(multiple, (nw // multiple) * multiple)
        nh = max(multiple, (nh // multiple) * multiple)
    return nw, nh


def draw_grid(img: Image.Image, step: int = 100) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    for x in range(step, w, step):
        d.line([(x, 0), (x, h)], fill=(255, 0, 255, 70), width=1)
        d.text((x + 2, 2), str(x), fill=(255, 0, 255, 230))
    for y in range(step, h, step):
        d.line([(0, y), (w, y)], fill=(255, 0, 255, 70), width=1)
        d.text((2, y + 2), str(y), fill=(255, 0, 255, 230))


def draw_cursor(img: Image.Image, x: float, y: float) -> None:
    d = ImageDraw.Draw(img, "RGBA")
    pts = [(x, y), (x, y + 16), (x + 4, y + 12), (x + 7, y + 18), (x + 9, y + 17), (x + 6, y + 11), (x + 11, y + 11)]
    d.polygon(pts, fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))


class Screen:
    def __init__(self, monitor: int = 1, max_long_edge: int = 1366, max_pixels: Optional[int] = None,
                 multiple: Optional[int] = None, grid: bool = False, cursor: bool = True,
                 image_format: str = "png", jpeg_quality: int = 80,
                 before_capture: Optional[Callable[[], None]] = None,
                 after_capture: Optional[Callable[[], None]] = None):
        self.monitor = monitor
        self.max_long_edge = max_long_edge
        self.max_pixels = max_pixels
        self.multiple = multiple
        self.grid = grid
        self.cursor = cursor
        self.image_format = "jpeg" if str(image_format).lower() in ("jpg", "jpeg") else "png"
        self.jpeg_quality = int(jpeg_quality)
        self.before_capture = before_capture
        self.after_capture = after_capture
        self.last: Optional[Frame] = None
        self._lock = threading.Lock()

    def _encode(self, img: Image.Image) -> tuple[bytes, str]:
        buf = io.BytesIO()
        if self.image_format == "jpeg":
            img.convert("RGB").save(buf, format="JPEG", quality=self.jpeg_quality)
            return buf.getvalue(), "image/jpeg"
        img.save(buf, format="PNG", compress_level=1)
        return buf.getvalue(), "image/png"

    def _monitor_rect(self, sct) -> dict:
        mons = sct.monitors
        idx = self.monitor if 0 < self.monitor < len(mons) else 1
        return mons[idx]

    def grab_raw(self) -> tuple[Image.Image, dict]:
        with self._lock:
            if self.before_capture:
                self.before_capture()
            try:
                with mss.mss() as sct:
                    mon = self._monitor_rect(sct)
                    raw = sct.grab(mon)
                    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                    return img, dict(mon)
            finally:
                if self.after_capture:
                    self.after_capture()

    def size(self) -> tuple[int, int]:
        """Screenshot size the model will see, without capturing."""
        with mss.mss() as sct:
            mon = self._monitor_rect(sct)
        return fit_size(mon["width"], mon["height"], self.max_long_edge, self.max_pixels, self.multiple)

    def capture(self) -> Frame:
        img, mon = self.grab_raw()
        w, h = img.size
        nw, nh = fit_size(w, h, self.max_long_edge, self.max_pixels, self.multiple)
        sx, sy = nw / w, nh / h
        if self.cursor and pyautogui is not None:
            try:
                cx, cy = pyautogui.position()
                rx, ry = cx - mon["left"], cy - mon["top"]
                if 0 <= rx < w and 0 <= ry < h:
                    draw_cursor(img, rx, ry)
            except Exception:
                pass
        if (nw, nh) != (w, h):
            img = img.resize((nw, nh), Image.BILINEAR, reducing_gap=2.0)
        if self.grid:
            draw_grid(img)
        data, mt = self._encode(img)
        self.last = Frame(data, nw, nh, (mon["left"], mon["top"]), sx, sy, mt)
        return self.last

    def zoom(self, region) -> Frame:
        """Crop a region given in screenshot coordinates at full resolution."""
        frame = self.last or self.capture()
        x0, y0, x1, y1 = [float(v) for v in region]
        if x1 <= x0 or y1 <= y0:
            raise ValueError("zoom region must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0")
        img, mon = self.grab_raw()
        box = (int(x0 / frame.scale_x), int(y0 / frame.scale_y),
               int(math.ceil(x1 / frame.scale_x)), int(math.ceil(y1 / frame.scale_y)))
        crop = img.crop(box)
        cw, ch = crop.size
        nw, nh = fit_size(cw, ch, self.max_long_edge, self.max_pixels)
        # upscale small regions so detail is legible
        up = min(self.max_long_edge / max(cw, ch), 4.0)
        if up > 1:
            nw, nh = int(cw * up), int(ch * up)
        if (nw, nh) != (cw, ch):
            crop = crop.resize((nw, nh), Image.LANCZOS)
        data, mt = self._encode(crop)
        return Frame(data, nw, nh, (mon["left"], mon["top"]), nw / max(cw, 1), nh / max(ch, 1), mt)

    def to_physical(self, x: float, y: float) -> tuple[int, int]:
        f = self.last or self.capture()
        px = f.origin[0] + int(round(float(x) / f.scale_x))
        py = f.origin[1] + int(round(float(y) / f.scale_y))
        return px, py

    def to_screenshot(self, px: int, py: int) -> tuple[int, int]:
        f = self.last or self.capture()
        return int(round((px - f.origin[0]) * f.scale_x)), int(round((py - f.origin[1]) * f.scale_y))


# ---------------------------------------------------------------- executor

ActionResult = tuple  # ("text", str) | ("image", Frame)


class Computer:
    """Executes toolset-style actions on the real desktop."""

    def __init__(self, screen: Screen, settle_delay: float = 0.5,
                 avoid_rect: Optional[Callable[[], Optional[tuple]]] = None,
                 hide_overlay: Optional[Callable[[], None]] = None,
                 show_overlay: Optional[Callable[[], None]] = None):
        self.screen = screen
        self.settle_delay = settle_delay
        self.avoid_rect = avoid_rect
        self.hide_overlay = hide_overlay
        self.show_overlay = show_overlay
        if pyautogui is not None:
            pyautogui.PAUSE = 0.03
            pyautogui.FAILSAFE = True
            # Only the top-left corner aborts, so clicks near other corners (window close buttons) work.
            pyautogui.FAILSAFE_POINTS = [(0, 0)]

    # -- helpers
    def _point(self, coord) -> tuple[int, int]:
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            raise ValueError(f"coordinate must be [x, y], got {coord!r}")
        x, y = self.screen.to_physical(coord[0], coord[1])
        if (x, y) == (0, 0):
            x, y = 1, 1  # never trip the failsafe corner ourselves
        return x, y

    def _covered(self, x: int, y: int) -> bool:
        if not self.avoid_rect:
            return False
        rects = self.avoid_rect()
        if rects and isinstance(rects[0], (int, float)):
            rects = [rects]
        return any(r and r[0] <= x < r[2] and r[1] <= y < r[3] for r in (rects or []))

    def _with_overlay_clear(self, points, fn):
        hide = any(self._covered(*p) for p in points) and self.hide_overlay and self.show_overlay
        if hide:
            self.hide_overlay()
            time.sleep(0.05)
        try:
            return fn()
        finally:
            if hide:
                self.show_overlay()

    @staticmethod
    def _modifiers(text: Optional[str]) -> list[str]:
        if not text:
            return []
        return [normalize_key(p) for p in re.split(r"[+\s]+", text) if p]

    @staticmethod
    def _check(stop: Optional[threading.Event]):
        if stop is not None and stop.is_set():
            raise Stopped()

    def _sleep(self, seconds: float, stop):
        end = time.time() + max(0.0, float(seconds))
        while time.time() < end:
            self._check(stop)
            time.sleep(max(0.0, min(0.1, end - time.time())))

    def _click(self, inp: dict, button: str, clicks: int):
        mods = self._modifiers(inp.get("text"))
        coord = inp.get("coordinate")
        pt = self._point(coord) if coord is not None else tuple(pyautogui.position())

        def go():
            for m in mods:
                pyautogui.keyDown(m)
            try:
                pyautogui.click(x=pt[0], y=pt[1], clicks=clicks, interval=0.06, button=button)
            finally:
                for m in reversed(mods):
                    pyautogui.keyUp(m)
        self._with_overlay_clear([pt], go)

    def type_text(self, text: str, stop):
        if all((32 <= ord(c) < 127) or c in "\n\t" for c in text):
            for i in range(0, len(text), 40):
                self._check(stop)
                pyautogui.write(text[i:i + 40], interval=0.008)
            return
        # Non-ASCII: paste through the clipboard, then restore it.
        import pyperclip
        try:
            old = pyperclip.paste()
        except Exception:
            old = None
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.15)
        if old is not None:
            try:
                pyperclip.copy(old)
            except Exception:
                pass

    # -- main entry
    def execute(self, name: str, inp: dict, stop: Optional[threading.Event] = None) -> ActionResult:
        self._check(stop)
        inp = inp or {}
        if name == "screenshot":
            return ("image", self.screen.capture())
        if name == "zoom":
            return ("image", self.screen.zoom(inp.get("region")))
        if name == "cursor_position":
            px, py = pyautogui.position()
            x, y = self.screen.to_screenshot(px, py)
            return ("text", f"X={x},Y={y}")
        if name in ("left_click", "right_click", "middle_click", "double_click", "triple_click"):
            button = {"right_click": "right", "middle_click": "middle"}.get(name, "left")
            clicks = {"double_click": 2, "triple_click": 3}.get(name, 1)
            self._click(inp, button, clicks)
        elif name == "mouse_move":
            x, y = self._point(inp.get("coordinate"))
            pyautogui.moveTo(x, y, duration=0.15)
        elif name == "left_click_drag":
            sx, sy = self._point(inp.get("start_coordinate"))
            ex, ey = self._point(inp.get("coordinate"))
            mods = self._modifiers(inp.get("text"))

            def drag():
                for m in mods:
                    pyautogui.keyDown(m)
                try:
                    pyautogui.moveTo(sx, sy, duration=0.1)
                    pyautogui.mouseDown(button="left")
                    pyautogui.moveTo(ex, ey, duration=0.5)
                    pyautogui.mouseUp(button="left")
                finally:
                    for m in reversed(mods):
                        pyautogui.keyUp(m)
            self._with_overlay_clear([(sx, sy), (ex, ey)], drag)
        elif name == "left_mouse_down":
            pyautogui.mouseDown(button="left")
        elif name == "left_mouse_up":
            pyautogui.mouseUp(button="left")
        elif name == "scroll":
            direction = str(inp.get("scroll_direction", "down")).lower()
            amount = max(1, min(int(inp.get("scroll_amount", 3) or 3), 50))
            if inp.get("coordinate") is not None:
                x, y = self._point(inp["coordinate"])
                pyautogui.moveTo(x, y, duration=0.1)
            mods = self._modifiers(inp.get("text"))
            for m in mods:
                pyautogui.keyDown(m)
            try:
                if direction in ("up", "down"):
                    winutil.wheel(amount if direction == "up" else -amount)
                elif direction in ("left", "right"):
                    winutil.wheel(amount if direction == "right" else -amount, horizontal=True)
                else:
                    raise ValueError(f"scroll_direction must be up/down/left/right, got {direction!r}")
            finally:
                for m in reversed(mods):
                    pyautogui.keyUp(m)
        elif name == "type":
            self.type_text(str(inp.get("text", "")), stop)
        elif name == "key":
            combos = parse_key_sequence(str(inp.get("text", "")))
            repeat = max(1, min(int(inp.get("repeat", 1) or 1), 100))
            for _ in range(repeat):
                for combo in combos:
                    self._check(stop)
                    pyautogui.hotkey(*combo)
        elif name == "hold_key":
            combo = parse_key_sequence(str(inp.get("text", "")))[0]
            for k in combo:
                pyautogui.keyDown(k)
            try:
                self._sleep(min(float(inp.get("duration", 1)), 300), stop)
            finally:
                for k in reversed(combo):
                    pyautogui.keyUp(k)
        elif name == "wait":
            self._sleep(min(float(inp.get("duration", 1)), 300), stop)
            return ("text", "OK")
        else:
            raise ValueError(f"Unsupported action: {name}")
        time.sleep(self.settle_delay)
        return ("text", "OK")


def describe(name: str, inp: dict) -> str:
    inp = inp or {}
    if "coordinate" in inp and name != "scroll":
        return f"{name} {tuple(inp['coordinate'])}" + (f" +{inp['text']}" if inp.get("text") else "")
    if name == "type":
        t = str(inp.get("text", ""))
        return f'type "{t[:40]}{"…" if len(t) > 40 else ""}"'
    if name in ("key", "hold_key"):
        return f"{name} {inp.get('text', '')}"
    if name == "scroll":
        return f"scroll {inp.get('scroll_direction')} x{inp.get('scroll_amount')}"
    if name == "wait":
        return f"wait {inp.get('duration')}s"
    return name
