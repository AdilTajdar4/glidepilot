"""Reads the physical cursor and Esc key on macOS and X11, through ctypes only."""

from __future__ import annotations

import ctypes
import ctypes.util
import threading

from glidepilot.platform.base import PlatformError


class X11Probe:
    name = "x11"

    def __init__(self) -> None:
        path = ctypes.util.find_library("X11")
        if not path:
            raise PlatformError("libX11 was not found; double-Esc and takeover need it.")
        x = ctypes.CDLL(path)
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char * 32]
        x.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, *[ctypes.c_void_p] * 7]
        self._x = x
        self._display = x.XOpenDisplay(None)
        if not self._display:
            raise PlatformError(
                "Cannot open the X11 display. Wayland sessions are not supported."
            )
        self._root = x.XDefaultRootWindow(self._display)
        self._escape = x.XKeysymToKeycode(self._display, 0xFF1B)
        self._lock = threading.Lock()  # this connection is used by several threads

    def cursor(self) -> tuple[int, int] | None:
        window = ctypes.c_ulong()
        x, y, ignored = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        mask = ctypes.c_uint()
        ref = ctypes.byref
        with self._lock:
            ok = self._x.XQueryPointer(
                self._display, self._root, ref(window), ref(window),
                ref(x), ref(y), ref(ignored), ref(ignored), ref(mask),
            )  # fmt: skip
        return (x.value, y.value) if ok else None

    def escape_down(self) -> bool:
        keys = (ctypes.c_char * 32)()
        with self._lock:
            self._x.XQueryKeymap(self._display, keys)
        return bool(keys.raw[self._escape // 8] & (1 << (self._escape % 8)))


class _CGPoint(ctypes.Structure):
    _fields_ = (("x", ctypes.c_double), ("y", ctypes.c_double))


class MacProbe:
    name = "quartz"
    _HID_STATE = 1  # kCGEventSourceStateHIDSystemState
    _ESCAPE = 53

    def __init__(self) -> None:
        services = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        services.CGEventCreate.restype = ctypes.c_void_p
        services.CGEventCreate.argtypes = [ctypes.c_void_p]
        services.CGEventGetLocation.restype = _CGPoint
        services.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        services.CGEventSourceKeyState.restype = ctypes.c_bool
        services.CGEventSourceKeyState.argtypes = [ctypes.c_int32, ctypes.c_uint16]
        core.CFRelease.argtypes = [ctypes.c_void_p]
        self._services = services
        self._core = core

    def cursor(self) -> tuple[int, int] | None:
        event = self._services.CGEventCreate(None)
        if not event:
            return None
        point = self._services.CGEventGetLocation(event)
        self._core.CFRelease(event)
        return round(point.x), round(point.y)

    def escape_down(self) -> bool:
        return bool(self._services.CGEventSourceKeyState(self._HID_STATE, self._ESCAPE))
