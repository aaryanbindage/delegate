"""Delegate Live: view and control any of your machines from the app.

A machine that allows Live runs a small server (port 7980, Tailscale address only by default).
A viewer trades the shared Delegate token for a one-time session ticket, then opens a WebSocket:
JPEG frames flow down (paced by the viewer's acks), mouse/keyboard events flow up.

Screen capture / input injection per OS:
  macOS    CoreGraphics via ctypes (needs Screen Recording + Accessibility permission)
  Windows  Pillow ImageGrab + SendInput
  Linux    Pillow ImageGrab (X11) + XTest (Wayland-only sessions aren't supported)
"""
import base64
import ctypes
import ctypes.util
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = 7980
# target width (None = native), jpeg quality, chroma subsampling (2 = 4:2:0, 0 = 4:4:4 for crisp text)
QUALITY = {"fast": (900, 50, 2), "balanced": (1600, 65, 2), "sharp": (None, 80, 0)}
MAX_FPS = 60          # while the screen is changing
IDLE_FPS = 10         # once it has been still for IDLE_AFTER seconds (still catches the next change quickly)
IDLE_AFTER = 2.0
IN_FLIGHT = 3         # frames sent but not yet drawn by the viewer


class LiveError(Exception):
    pass


# ====================================================================== keyboard maps
# Browser KeyboardEvent.code -> native key. Physical keys, so the host's own layout applies.
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

MAC_KEYS = {
    "KeyA": 0, "KeyS": 1, "KeyD": 2, "KeyF": 3, "KeyH": 4, "KeyG": 5, "KeyZ": 6, "KeyX": 7, "KeyC": 8, "KeyV": 9,
    "IntlBackslash": 10, "KeyB": 11, "KeyQ": 12, "KeyW": 13, "KeyE": 14, "KeyR": 15, "KeyY": 16, "KeyT": 17,
    "Digit1": 18, "Digit2": 19, "Digit3": 20, "Digit4": 21, "Digit6": 22, "Digit5": 23, "Equal": 24, "Digit9": 25,
    "Digit7": 26, "Minus": 27, "Digit8": 28, "Digit0": 29, "BracketRight": 30, "KeyO": 31, "KeyU": 32,
    "BracketLeft": 33, "KeyI": 34, "KeyP": 35, "Enter": 36, "KeyL": 37, "KeyJ": 38, "Quote": 39, "KeyK": 40,
    "Semicolon": 41, "Backslash": 42, "Comma": 43, "Slash": 44, "KeyN": 45, "KeyM": 46, "Period": 47, "Tab": 48,
    "Space": 49, "Backquote": 50, "Backspace": 51, "Escape": 53, "MetaRight": 54, "MetaLeft": 55, "ShiftLeft": 56,
    "CapsLock": 57, "AltLeft": 58, "ControlLeft": 59, "ShiftRight": 60, "AltRight": 61, "ControlRight": 62,
    "F17": 64, "NumpadDecimal": 65, "NumpadMultiply": 67, "NumpadAdd": 69, "NumLock": 71, "NumpadDivide": 75,
    "NumpadEnter": 76, "NumpadSubtract": 78, "F18": 79, "F19": 80, "NumpadEqual": 81, "Numpad0": 82, "Numpad1": 83,
    "Numpad2": 84, "Numpad3": 85, "Numpad4": 86, "Numpad5": 87, "Numpad6": 88, "Numpad7": 89, "F20": 90,
    "Numpad8": 91, "Numpad9": 92, "F5": 96, "F6": 97, "F7": 98, "F3": 99, "F8": 100, "F9": 101, "F11": 103,
    "F13": 105, "F16": 106, "F14": 107, "F10": 109, "ContextMenu": 110, "F12": 111, "F15": 113, "Insert": 114,
    "Home": 115, "PageUp": 116, "Delete": 117, "F4": 118, "End": 119, "F2": 120, "PageDown": 121, "F1": 122,
    "ArrowLeft": 123, "ArrowRight": 124, "ArrowDown": 125, "ArrowUp": 126,
}
MAC_MOD_FLAGS = {56: 0x20000, 60: 0x20000, 59: 0x40000, 62: 0x40000, 58: 0x80000, 61: 0x80000,
                 55: 0x100000, 54: 0x100000}

WIN_KEYS = {
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "ShiftLeft": 0xA0, "ShiftRight": 0xA1, "ControlLeft": 0xA2,
    "ControlRight": 0xA3, "AltLeft": 0xA4, "AltRight": 0xA5, "Pause": 0x13, "CapsLock": 0x14, "Escape": 0x1B,
    "Space": 0x20, "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24, "ArrowLeft": 0x25,
    "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28, "PrintScreen": 0x2C, "Insert": 0x2D, "Delete": 0x2E,
    "MetaLeft": 0x5B, "MetaRight": 0x5C, "ContextMenu": 0x5D, "NumpadMultiply": 0x6A, "NumpadAdd": 0x6B,
    "NumpadSubtract": 0x6D, "NumpadDecimal": 0x6E, "NumpadDivide": 0x6F, "NumLock": 0x90, "ScrollLock": 0x91,
    "Semicolon": 0xBA, "Equal": 0xBB, "Comma": 0xBC, "Minus": 0xBD, "Period": 0xBE, "Slash": 0xBF,
    "Backquote": 0xC0, "BracketLeft": 0xDB, "Backslash": 0xDC, "BracketRight": 0xDD, "Quote": 0xDE,
    "IntlBackslash": 0xE2, "NumpadEnter": 0x0D,
}
WIN_KEYS.update({f"Key{c}": ord(c) for c in _LETTERS})
WIN_KEYS.update({f"Digit{i}": 0x30 + i for i in range(10)})
WIN_KEYS.update({f"Numpad{i}": 0x60 + i for i in range(10)})
WIN_KEYS.update({f"F{i}": 0x6F + i for i in range(1, 25)})
WIN_EXTENDED = {"ControlRight", "AltRight", "Insert", "Delete", "Home", "End", "PageUp", "PageDown", "ArrowLeft",
                "ArrowUp", "ArrowRight", "ArrowDown", "NumpadEnter", "NumpadDivide", "MetaLeft", "MetaRight",
                "ContextMenu", "PrintScreen", "NumLock"}

X11_KEYS = {
    "Backspace": "BackSpace", "Tab": "Tab", "Enter": "Return", "ShiftLeft": "Shift_L", "ShiftRight": "Shift_R",
    "ControlLeft": "Control_L", "ControlRight": "Control_R", "AltLeft": "Alt_L", "AltRight": "Alt_R",
    "MetaLeft": "Super_L", "MetaRight": "Super_R", "Pause": "Pause", "CapsLock": "Caps_Lock", "Escape": "Escape",
    "Space": "space", "PageUp": "Prior", "PageDown": "Next", "End": "End", "Home": "Home", "ArrowLeft": "Left",
    "ArrowUp": "Up", "ArrowRight": "Right", "ArrowDown": "Down", "PrintScreen": "Print", "Insert": "Insert",
    "Delete": "Delete", "ContextMenu": "Menu", "NumpadMultiply": "KP_Multiply", "NumpadAdd": "KP_Add",
    "NumpadSubtract": "KP_Subtract", "NumpadDecimal": "KP_Decimal", "NumpadDivide": "KP_Divide",
    "NumpadEnter": "KP_Enter", "NumLock": "Num_Lock", "ScrollLock": "Scroll_Lock", "Semicolon": "semicolon",
    "Equal": "equal", "Comma": "comma", "Minus": "minus", "Period": "period", "Slash": "slash",
    "Backquote": "grave", "BracketLeft": "bracketleft", "Backslash": "backslash", "BracketRight": "bracketright",
    "Quote": "apostrophe", "IntlBackslash": "less",
}
X11_KEYS.update({f"Key{c}": c.lower() for c in _LETTERS})
X11_KEYS.update({f"Digit{i}": str(i) for i in range(10)})
X11_KEYS.update({f"Numpad{i}": f"KP_{i}" for i in range(10)})
X11_KEYS.update({f"F{i}": f"F{i}" for i in range(1, 25)})


# ====================================================================== screens
class Screen:
    """Primary display: grab() -> (PIL.Image RGB, signature); input events use 0..1 coordinates."""
    platform = sys.platform

    def grab(self):
        raise NotImplementedError

    def move(self, x, y): pass
    def button(self, x, y, b, down, clicks=1): pass
    def wheel(self, dx, dy): pass
    def key(self, code, down): pass
    def text(self, s): pass
    def release_all(self): pass


def _pil():
    try:
        from PIL import Image
        return Image
    except ImportError:
        raise LiveError("Delegate Live needs Pillow (pip install pillow); the desktop app includes it.")


class FakeScreen(Screen):
    """Synthetic screen for tests (DELEGATE_LIVE_FAKE=1): changes every frame, records input."""
    platform = "fake"

    def __init__(self):
        self.events, self.n = [], 0

    def grab(self):
        Image = _pil()
        self.n += 1
        im = Image.new("RGB", (320, 200), ((self.n * 40) % 256, 90, 160))
        return im, self.n

    def move(self, x, y): self.events.append(("move", round(x, 3), round(y, 3)))
    def button(self, x, y, b, down, clicks=1): self.events.append(("button", b, down))
    def wheel(self, dx, dy): self.events.append(("wheel", dx, dy))
    def key(self, code, down): self.events.append(("key", code, down))
    def text(self, s): self.events.append(("text", s))


class MacScreen(Screen):
    platform = "darwin"

    class _Pt(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    class _Rect(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]

    def __init__(self):
        vp, u32 = ctypes.c_void_p, ctypes.c_uint32
        cg = self.cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

        def sig(lib, name, res, *args):
            f = getattr(lib, name)
            f.restype, f.argtypes = res, list(args)
        sig(cg, "CGMainDisplayID", u32)
        sig(cg, "CGDisplayBounds", self._Rect, u32)
        sig(cg, "CGDisplayCreateImage", vp, u32)
        for n in ("CGImageGetWidth", "CGImageGetHeight", "CGImageGetBytesPerRow", "CGImageGetBitsPerPixel",
                  "CGImageGetBitmapInfo"):
            sig(cg, n, ctypes.c_size_t, vp)
        sig(cg, "CGImageGetDataProvider", vp, vp)
        sig(cg, "CGDataProviderCopyData", vp, vp)
        sig(cf, "CFDataGetBytePtr", vp, vp)
        sig(cf, "CFDataGetLength", ctypes.c_long, vp)
        sig(cf, "CFRelease", None, vp)
        sig(cg, "CGEventCreateMouseEvent", vp, vp, u32, self._Pt, u32)
        sig(cg, "CGEventCreateKeyboardEvent", vp, vp, ctypes.c_uint16, ctypes.c_bool)
        sig(cg, "CGEventCreateScrollWheelEvent2", vp, vp, u32, u32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32)
        sig(cg, "CGEventSetIntegerValueField", None, vp, u32, ctypes.c_int64)
        sig(cg, "CGEventSetFlags", None, vp, ctypes.c_uint64)
        sig(cg, "CGEventPost", None, u32, vp)
        sig(cg, "CGEventKeyboardSetUnicodeString", None, vp, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16))
        self.display = cg.CGMainDisplayID()
        self.lock = threading.Lock()
        self.held_buttons, self.held_keys = set(), set()
        self._data = None  # CFData backing the last frame (zero-copy; freed on the next grab)

    def grab(self):
        """Zero-copy: the image points straight at CoreGraphics' pixel buffer, which stays alive until the
        next grab(). Pixels are BGRX, so the image is labelled RGBX with red/blue swapped (bgr=True);
        encode() swaps them back after downscaling, where it's cheap."""
        Image = _pil()
        cg, cf = self.cg, self.cf
        if self._data:
            cf.CFRelease(self._data)
            self._data = None
        img = cg.CGDisplayCreateImage(self.display)
        if not img:
            raise LiveError("couldn't capture the screen")
        try:
            w, h, bpr = cg.CGImageGetWidth(img), cg.CGImageGetHeight(img), cg.CGImageGetBytesPerRow(img)
            if cg.CGImageGetBitsPerPixel(img) != 32:
                raise LiveError("unsupported screen pixel format")
            self._data = cg.CGDataProviderCopyData(cg.CGImageGetDataProvider(img))
        finally:
            cf.CFRelease(img)
        buf = (ctypes.c_char * cf.CFDataGetLength(self._data)).from_address(cf.CFDataGetBytePtr(self._data))
        im = Image.frombuffer("RGBX", (w, h), buf, "raw", "RGBX", bpr, 1)
        im.bgr = True
        return im, zlib.adler32(buf)

    def _pt(self, x, y):
        b = self.cg.CGDisplayBounds(self.display)
        return self._Pt(b.x + x * b.w, b.y + y * b.h)

    def _flags(self):
        f = 0
        for k in self.held_keys:
            f |= MAC_MOD_FLAGS.get(k, 0)
        return f

    def _post(self, ev):
        if ev:
            self.cg.CGEventSetFlags(ev, self._flags())
            self.cg.CGEventPost(0, ev)  # kCGHIDEventTap
            self.cf.CFRelease(ev)

    def move(self, x, y):
        with self.lock:
            if 0 in self.held_buttons:
                t, b = 6, 0          # left dragged
            elif 2 in self.held_buttons:
                t, b = 7, 1          # right dragged
            elif 1 in self.held_buttons:
                t, b = 27, 2         # other dragged
            else:
                t, b = 5, 0          # moved
            self._post(self.cg.CGEventCreateMouseEvent(None, t, self._pt(x, y), b))

    def button(self, x, y, b, down, clicks=1):
        types = {0: (1, 2, 0), 2: (3, 4, 1), 1: (25, 26, 2)}  # browser button -> (down, up, cg button)
        if b not in types:
            return
        d, u, cgb = types[b]
        with self.lock:
            (self.held_buttons.add if down else self.held_buttons.discard)(b)
            ev = self.cg.CGEventCreateMouseEvent(None, d if down else u, self._pt(x, y), cgb)
            if ev:
                self.cg.CGEventSetIntegerValueField(ev, 1, max(1, min(3, int(clicks))))  # kCGMouseEventClickState
            self._post(ev)

    def wheel(self, dx, dy):
        with self.lock:
            self._post(self.cg.CGEventCreateScrollWheelEvent2(None, 0, 2, int(-dy), int(-dx), 0))

    def key(self, code, down):
        kc = MAC_KEYS.get(code)
        if kc is None:
            return
        with self.lock:
            if kc in MAC_MOD_FLAGS:
                (self.held_keys.add if down else self.held_keys.discard)(kc)
            self._post(self.cg.CGEventCreateKeyboardEvent(None, kc, bool(down)))

    def text(self, s):
        units = s.encode("utf-16-le")
        chars = [struct.unpack_from("<H", units, i)[0] for i in range(0, len(units), 2)]
        with self.lock:
            for i in range(0, len(chars), 16):
                chunk = chars[i:i + 16]
                arr = (ctypes.c_uint16 * len(chunk))(*chunk)
                for down in (True, False):
                    ev = self.cg.CGEventCreateKeyboardEvent(None, 0, down)
                    if ev:
                        self.cg.CGEventKeyboardSetUnicodeString(ev, len(chunk), arr)
                        self.cg.CGEventPost(0, ev)
                        self.cf.CFRelease(ev)
                time.sleep(0.005)

    def release_all(self):
        for b in list(self.held_buttons):
            self.button(0, 0, b, False)
        for kc in list(self.held_keys):
            with self.lock:
                self.held_keys.discard(kc)
                self._post(self.cg.CGEventCreateKeyboardEvent(None, kc, False))


class WinScreen(Screen):
    platform = "win32"

    def __init__(self):
        from ctypes import wintypes
        self.user32 = ctypes.windll.user32
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels for capture + input
        except Exception:
            try:
                self.user32.SetProcessDPIAware()
            except Exception:
                pass
        ULONG_PTR = ctypes.c_size_t

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_int32),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        self.MOUSEINPUT, self.KEYBDINPUT, self.INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        self.lock = threading.Lock()
        self.held_buttons, self.held_keys = set(), set()

    def _send(self, *inputs):
        arr = (self.INPUT * len(inputs))(*inputs)
        self.user32.SendInput(len(inputs), arr, ctypes.sizeof(self.INPUT))

    def _mouse(self, flags, x=None, y=None, data=0):
        mi = self.MOUSEINPUT(0, 0, data, flags, 0, 0)
        if x is not None:
            mi.dx, mi.dy = int(max(0, min(1, x)) * 65535), int(max(0, min(1, y)) * 65535)
            mi.dwFlags |= 0x0001 | 0x8000  # MOVE | ABSOLUTE
        inp = self.INPUT(0)
        inp.u.mi = mi
        return inp

    def grab(self):
        from PIL import ImageGrab
        im = ImageGrab.grab()
        if im.mode != "RGB":
            im = im.convert("RGB")
        return im, zlib.adler32(im.tobytes())

    def move(self, x, y):
        with self.lock:
            self._send(self._mouse(0, x, y))

    def button(self, x, y, b, down, clicks=1):
        flags = {0: (0x2, 0x4), 2: (0x8, 0x10), 1: (0x20, 0x40)}.get(b)
        if not flags:
            return
        with self.lock:
            (self.held_buttons.add if down else self.held_buttons.discard)(b)
            self._send(self._mouse(flags[0] if down else flags[1], x, y))

    def wheel(self, dx, dy):
        with self.lock:
            if dy:
                self._send(self._mouse(0x0800, data=int(-dy * 1.2)))
            if dx:
                self._send(self._mouse(0x1000, data=int(dx * 1.2)))

    def key(self, code, down):
        vk = WIN_KEYS.get(code)
        if vk is None:
            return
        flags = (0x1 if code in WIN_EXTENDED else 0) | (0 if down else 0x2)
        with self.lock:
            (self.held_keys.add if down else self.held_keys.discard)(code)
            inp = self.INPUT(1)
            inp.u.ki = self.KEYBDINPUT(vk, self.user32.MapVirtualKeyW(vk, 0) & 0xFFFF, flags, 0, 0)
            self._send(inp)

    def text(self, s):
        units = s.encode("utf-16-le")
        with self.lock:
            for i in range(0, len(units), 2):
                u = struct.unpack_from("<H", units, i)[0]
                ins = []
                for up in (0, 0x2):
                    inp = self.INPUT(1)
                    inp.u.ki = self.KEYBDINPUT(0, u, 0x4 | up, 0, 0)  # KEYEVENTF_UNICODE
                    ins.append(inp)
                self._send(*ins)

    def release_all(self):
        for b in list(self.held_buttons):
            self.button(0, 0, b, False)
        for c in list(self.held_keys):
            self.key(c, False)


class X11Screen(Screen):
    platform = "linux"

    def __init__(self):
        if not os.environ.get("DISPLAY"):
            raise LiveError("Delegate Live needs an X11 session (DISPLAY isn't set). "
                            "Wayland-only desktops aren't supported yet; log in with an X11/Xorg session.")
        xlib, xtst = ctypes.util.find_library("X11"), ctypes.util.find_library("Xtst")
        if not xlib or not xtst:
            raise LiveError("Delegate Live needs libX11 and libXtst (e.g. sudo apt install libxtst6).")
        vp = ctypes.c_void_p
        x, t = self.x, self.t = ctypes.CDLL(xlib), ctypes.CDLL(xtst)
        x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = vp, [ctypes.c_char_p]
        x.XDefaultScreen.argtypes = [vp]
        x.XDisplayWidth.argtypes = x.XDisplayHeight.argtypes = [vp, ctypes.c_int]
        x.XStringToKeysym.restype, x.XStringToKeysym.argtypes = ctypes.c_ulong, [ctypes.c_char_p]
        x.XKeysymToKeycode.restype, x.XKeysymToKeycode.argtypes = ctypes.c_ubyte, [vp, ctypes.c_ulong]
        x.XFlush.argtypes = [vp]
        t.XTestFakeMotionEvent.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeButtonEvent.argtypes = [vp, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeKeyEvent.argtypes = [vp, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise LiveError("couldn't open the X display")
        scr = x.XDefaultScreen(self.dpy)
        self.w, self.h = x.XDisplayWidth(self.dpy, scr), x.XDisplayHeight(self.dpy, scr)
        self.lock = threading.Lock()
        self.held_buttons, self.held_keys = set(), set()
        self.acc = [0.0, 0.0]

    def grab(self):
        from PIL import ImageGrab
        im = ImageGrab.grab()
        if im.mode != "RGB":
            im = im.convert("RGB")
        return im, zlib.adler32(im.tobytes())

    def _xy(self, x, y):
        return int(max(0, min(1, x)) * (self.w - 1)), int(max(0, min(1, y)) * (self.h - 1))

    def move(self, x, y):
        with self.lock:
            self.t.XTestFakeMotionEvent(self.dpy, -1, *self._xy(x, y), 0)
            self.x.XFlush(self.dpy)

    def button(self, x, y, b, down, clicks=1):
        xb = {0: 1, 1: 2, 2: 3}.get(b)
        if not xb:
            return
        with self.lock:
            (self.held_buttons.add if down else self.held_buttons.discard)(b)
            self.t.XTestFakeMotionEvent(self.dpy, -1, *self._xy(x, y), 0)
            self.t.XTestFakeButtonEvent(self.dpy, xb, int(bool(down)), 0)
            self.x.XFlush(self.dpy)

    def wheel(self, dx, dy):
        with self.lock:
            self.acc[0] += dx
            self.acc[1] += dy
            for i, (neg, pos) in ((1, (4, 5)), (0, (6, 7))):
                while abs(self.acc[i]) >= 50:
                    btn = pos if self.acc[i] > 0 else neg
                    self.t.XTestFakeButtonEvent(self.dpy, btn, 1, 0)
                    self.t.XTestFakeButtonEvent(self.dpy, btn, 0, 0)
                    self.acc[i] -= 50 if self.acc[i] > 0 else -50
            self.x.XFlush(self.dpy)

    def key(self, code, down):
        name = X11_KEYS.get(code)
        if not name:
            return
        with self.lock:
            kc = self.x.XKeysymToKeycode(self.dpy, self.x.XStringToKeysym(name.encode()))
            if kc:
                (self.held_keys.add if down else self.held_keys.discard)(code)
                self.t.XTestFakeKeyEvent(self.dpy, kc, int(bool(down)), 0)
                self.x.XFlush(self.dpy)

    def text(self, s):
        if shutil.which("xdotool"):
            subprocess.run(["xdotool", "type", "--delay", "8", "--", s], timeout=60)

    def release_all(self):
        for b in list(self.held_buttons):
            self.button(0, 0, b, False)
        for c in list(self.held_keys):
            self.key(c, False)


def make_screen():
    if os.environ.get("DELEGATE_LIVE_FAKE"):
        return FakeScreen()
    _pil()
    if sys.platform == "darwin":
        return MacScreen()
    if os.name == "nt":
        return WinScreen()
    if sys.platform.startswith("linux"):
        return X11Screen()
    raise LiveError(f"Delegate Live doesn't support {sys.platform} yet")


# ====================================================================== macOS permissions
def mac_permissions():
    """{'screen': bool, 'control': bool} on macOS, None elsewhere."""
    if sys.platform != "darwin" or os.environ.get("DELEGATE_LIVE_FAKE"):
        return None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        ax = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        return {"screen": bool(cg.CGPreflightScreenCaptureAccess()), "control": bool(ax.AXIsProcessTrusted())}
    except Exception:
        return None


def mac_request(kind):
    """Trigger the system prompt (adds the app to the list) and open the matching Settings pane."""
    try:
        if kind == "screen":
            cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
            cg.CGRequestScreenCaptureAccess()
        else:
            cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            ax = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            vp = ctypes.c_void_p
            cf.CFDictionaryCreate.restype = vp
            cf.CFDictionaryCreate.argtypes = [vp, vp, vp, ctypes.c_long, vp, vp]
            cf.CFRelease.argtypes = [vp]
            ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
            ax.AXIsProcessTrustedWithOptions.argtypes = [vp]
            keys = (vp * 1)(vp.in_dll(ax, "kAXTrustedCheckOptionPrompt").value)
            vals = (vp * 1)(vp.in_dll(cf, "kCFBooleanTrue").value)
            d = cf.CFDictionaryCreate(None, keys, vals, 1,
                                      ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                      ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
            ax.AXIsProcessTrustedWithOptions(d)
            cf.CFRelease(d)
    except Exception:
        pass
    pane = "Privacy_ScreenCapture" if kind == "screen" else "Privacy_Accessibility"
    subprocess.Popen(["open", f"x-apple.systempreferences:com.apple.preference.security?{pane}"])


def notify(title, message):
    """Best-effort desktop notification so the host always knows someone connected."""
    try:
        if sys.platform == "darwin":
            q = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            subprocess.Popen(["osascript", "-e", f'display notification "{q(message)}" with title "{q(title)}"'])
        elif sys.platform.startswith("linux") and shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", "Delegate", title, message])
    except Exception:
        pass


# ====================================================================== websocket (server side)
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WS:
    def __init__(self, rfile, wfile):
        self.r, self.w = rfile, wfile
        self.lock = threading.Lock()
        self.closed = False

    def _read(self, n):
        b = self.r.read(n)
        if b is None or len(b) < n:
            raise ConnectionError("closed")
        return b

    def recv(self):
        """Next text/binary message (str or bytes). Raises ConnectionError when the peer is gone."""
        buf, kind = b"", None
        while True:
            b1, b2 = self._read(2)
            op, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > 4 << 20:
                raise ConnectionError("message too large")
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n) if n else b""
            if mask and n:
                m = (mask * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")
            if op == 0x8:
                self.close()
                raise ConnectionError("closed")
            if op == 0x9:
                self.send(data, 0xA)
                continue
            if op == 0xA:
                continue
            if op in (0x1, 0x2):
                kind, buf = op, data
            elif op == 0x0:
                buf += data
            if b1 & 0x80:
                return buf.decode("utf-8", "replace") if kind == 0x1 else buf

    def send(self, data, op=None):
        if isinstance(data, str):
            data, op = data.encode(), op or 0x1
        op = op or 0x2
        n = len(data)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([n])
        elif n < 1 << 16:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        with self.lock:
            if self.closed:
                raise ConnectionError("closed")
            self.w.write(head + data)
            self.w.flush()

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                try:
                    self.w.write(b"\x88\x00")
                    self.w.flush()
                except Exception:
                    pass


# ====================================================================== host
class Viewer:
    def __init__(self, vid, name, control):
        self.id, self.name, self.control, self.since = vid, name, control, time.time()
        self.ws = None
        self.credits = IN_FLIGHT
        self.quality = "balanced"
        self.sent = None        # (frame seq, quality) last sent; None = send the current frame now
        self.frames = 0
        self.bytes = 0


def encode(im, quality):
    """Downscale by a whole factor (box filter: ~6x faster than a free resize), then JPEG."""
    Image = _pil()
    target, q, sub = QUALITY.get(quality, QUALITY["balanced"])
    bgr = getattr(im, "bgr", False)
    if target:
        f = round(im.width / target)
        if f >= 2:
            im = im.reduce(f)
    if bgr:
        b, g, r = im.split()[:3]
        im = Image.merge("RGB", (r, g, b))
    elif im.mode != "RGB":
        im = im.convert("RGB")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=q, subsampling=sub)
    return out.getvalue()


class LiveHost:
    """Shares this machine's screen with viewers holding the Delegate token."""

    def __init__(self, token, name, view_only=False, bind=None, port=None, on_change=None, screen=None):
        self.token, self.name, self.view_only = token, name, view_only
        self.bind, self.port = bind, int(port or os.environ.get("DELEGATE_LIVE_PORT") or PORT)
        self.on_change = on_change or (lambda: None)
        self.screen = screen
        self.sessions = {}      # ticket -> (viewer name, created)
        self.viewers = {}       # id -> Viewer
        self.lock = threading.Lock()
        self.httpd = None
        self.error = None
        # one capture thread feeds every viewer: cache = {quality: jpeg} for frame number `seq`
        self.pub = threading.Condition()
        self.seq, self.cache, self._sig = 0, {}, None
        self._producer = None

    # ----- lifecycle -----
    def start(self):
        from . import tailscale
        bind = self.bind or os.environ.get("DELEGATE_LIVE_BIND")
        if not bind:
            me = tailscale.self_node()
            if not me or not me.get("ip"):
                raise LiveError("Delegate Live needs Tailscale running on this machine (it encrypts the connection).")
            bind = me["ip"]
        if self.screen is None:
            self.screen = make_screen()
        try:
            self.httpd = ThreadingHTTPServer((bind, self.port), _handler(self))
        except OSError as e:
            raise LiveError(f"couldn't listen on {bind}:{self.port}: {e.strerror or e}")
        self.httpd.daemon_threads = True
        self.bind = bind
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    @property
    def url(self):
        host = f"[{self.bind}]" if ":" in self.bind else self.bind
        return f"http://{host}:{self.port}"

    def stop(self):
        self.kick()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def kick(self, vid=None):
        with self.lock:
            vs = [v for k, v in self.viewers.items() if vid is None or k == vid]
        for v in vs:
            if v.ws:
                v.ws.close()
        with self.pub:
            self.pub.notify_all()

    def viewer_list(self):
        with self.lock:
            return [{"id": v.id, "name": v.name, "control": v.control, "since": v.since}
                    for v in self.viewers.values()]

    # ----- sessions -----
    def new_session(self, viewer_name):
        now = time.time()
        with self.lock:
            for t, (_, created) in list(self.sessions.items()):
                if now - created > 60:
                    del self.sessions[t]
            ticket = secrets.token_urlsafe(24)
            self.sessions[ticket] = (str(viewer_name or "a device")[:64], now)
        return ticket

    def take_session(self, ticket):
        with self.lock:
            s = self.sessions.pop(ticket or "", None)
        if not s or time.time() - s[1] > 60:
            return None
        return s[0]

    # ----- frames -----
    def _produce(self):
        """Capture + encode as fast as the screen changes (up to MAX_FPS), independent of the network.
        Senders always ship the newest frame, so a slow link drops frames instead of lagging."""
        still_since, last_err = time.time(), 0
        while True:
            with self.lock:
                viewers = list(self.viewers.values())
                if not viewers:
                    self._producer = None
                    return
            t0 = time.time()
            try:
                im, sig = self.screen.grab()
            except Exception as e:  # noqa: BLE001 - tell the viewers, keep trying
                if t0 - last_err > 3:
                    last_err = t0
                    for v in viewers:
                        try:
                            v.ws.send(json.dumps({"t": "error", "message": str(e)}))
                        except Exception:
                            pass
                time.sleep(0.5)
                continue
            wanted = {v.quality for v in viewers}
            if sig != self._sig:
                fresh = {q: encode(im, q) for q in wanted}
                with self.pub:
                    self.seq, self.cache, self._sig = self.seq + 1, fresh, sig
                    self.pub.notify_all()
                still_since = t0
            else:
                with self.pub:
                    missing = wanted - set(self.cache)
                if missing:  # a viewer switched quality: re-encode the current frame for it
                    extra = {q: encode(im, q) for q in missing}
                    with self.pub:
                        self.cache.update(extra)
                        self.pub.notify_all()
            fps = MAX_FPS if t0 - still_since < IDLE_AFTER else IDLE_FPS
            time.sleep(max(0.0, 1 / fps - (time.time() - t0)))

    def stream(self, ws, viewer_name):
        v = Viewer(secrets.token_hex(4), viewer_name, not self.view_only)
        v.ws = ws
        with self.lock:
            self.viewers[v.id] = v
            if self._producer is None:
                self._sig = None  # make the first frame for a new session fresh
                self._producer = threading.Thread(target=self._produce, daemon=True)
                self._producer.start()
        self.on_change()
        notify("Delegate Live", f"{viewer_name} is {'controlling' if v.control else 'viewing'} this screen")
        try:
            ws.send(json.dumps({"t": "hello", "name": self.name, "platform": self.screen.platform,
                                "control": v.control}))
            threading.Thread(target=self._reader, args=(v,), daemon=True).start()
            while not ws.closed:
                with self.pub:
                    while not ws.closed and not (v.credits > 0 and v.quality in self.cache
                                                 and v.sent != (self.seq, v.quality)):
                        self.pub.wait(0.5)
                    if ws.closed:
                        break
                    data, v.sent = self.cache[v.quality], (self.seq, v.quality)
                    v.credits -= 1
                ws.send(data)
                v.frames += 1
                v.bytes += len(data)
        except (ConnectionError, OSError):
            pass
        finally:
            ws.close()
            with self.pub:
                self.pub.notify_all()
            try:
                self.screen.release_all()
            except Exception:
                pass
            with self.lock:
                self.viewers.pop(v.id, None)
            self.on_change()

    def _reader(self, v):
        ws, scr = v.ws, self.screen
        try:
            while not ws.closed:
                msg = ws.recv()
                if not isinstance(msg, str):
                    continue
                try:
                    e = json.loads(msg)
                except ValueError:
                    continue
                t = e.get("t")
                if t in ("ack", "q", "refresh"):
                    with self.pub:
                        if t == "ack":
                            v.credits = min(IN_FLIGHT, v.credits + 1)
                        elif t == "q":
                            v.quality = e.get("v") if e.get("v") in QUALITY else "balanced"
                        else:
                            v.sent = None
                        self.pub.notify_all()
                    continue
                if not v.control or self.view_only:
                    continue
                try:
                    x, y = float(e.get("x", 0)), float(e.get("y", 0))
                    if t == "m":
                        scr.move(x, y)
                    elif t == "d":
                        scr.button(x, y, int(e.get("b", 0)), True, int(e.get("n", 1)))
                    elif t == "u":
                        scr.button(x, y, int(e.get("b", 0)), False)
                    elif t == "w":
                        scr.wheel(float(e.get("dx", 0)), float(e.get("dy", 0)))
                    elif t == "k":
                        scr.key(str(e.get("c", "")), bool(e.get("p")))
                    elif t == "text":
                        scr.text(str(e.get("s", ""))[:5000])
                    elif t == "release":
                        scr.release_all()
                except Exception:
                    pass
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            ws.close()
            with self.pub:
                self.pub.notify_all()


def _handler(host):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body):
            b = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _authed(self):
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), f"Bearer {host.token}".encode())

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/live/info":
                return self._send(200, {"live": True, "name": host.name, "platform": host.screen.platform,
                                        "view_only": host.view_only})
            if u.path != "/live/ws":
                return self._send(404, {"error": "not found"})
            ticket = (parse_qs(u.query).get("s") or [""])[0]
            key = self.headers.get("Sec-WebSocket-Key")
            if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
                return self._send(400, {"error": "websocket required"})
            viewer = host.take_session(ticket)
            if viewer is None:
                return self._send(403, {"error": "invalid or expired session"})
            accept = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            self.wfile.flush()
            self.connection.settimeout(None)
            self.close_connection = True
            host.stream(WS(self.rfile, self.wfile), viewer)

        def do_POST(self):
            if urlparse(self.path).path != "/live/session":
                return self._send(404, {"error": "not found"})
            if not self._authed():
                return self._send(401, {"error": "bad token"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = {}
            ticket = host.new_session(body.get("viewer"))
            self._send(200, {"session": ticket, "name": host.name, "platform": host.screen.platform,
                             "view_only": host.view_only})
    return H


# ====================================================================== viewer helpers
def open_session(url, token, viewer):
    """Ask a host for a session ticket. Returns dict with ws URL etc."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/live/session", data=json.dumps({"viewer": viewer}).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            info = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise LiveError("That machine rejected the token. Are both connected to the same Delegate server?")
        raise LiveError(f"That machine answered HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise LiveError(f"Couldn't reach that machine ({getattr(e, 'reason', e)}). Is Delegate open there "
                        "with Live turned on, and is Tailscale connected on both?")
    ws = "ws" + url.rstrip("/")[len("http"):] + "/live/ws?s=" + info["session"]
    return dict(info, ws=ws)
