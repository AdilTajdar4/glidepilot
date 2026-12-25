"""Native Windows input, cursor and window access through ctypes. No packages needed.

Structures use fixed-size integer types, so their layout can be checked on any OS.
"""

from __future__ import annotations

import ctypes
import os
import time
from typing import Any

from glidepilot.platform.base import PlatformError, WindowInfo
from glidepilot.platform.window import wait_until

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
WHEEL_DELTA = 120
SM_SWAPBUTTON = 23
BUTTON_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010)}
VK_ESCAPE = 0x1B
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

VIRTUAL_KEYS = {
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD, "playpause": 0xB3,
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21,
    "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D, "ctrl": 0x11, "alt": 0x12,
    "shift": 0x10, "win": 0x5B, "cmd": 0x5B, **{f"f{n}": 0x6F + n for n in range(1, 25)},
}  # fmt: skip
EXTENDED_KEYS = frozenset(
    {
        "volumeup", "volumedown", "mute", "playpause",
        "delete", "insert", "home", "end", "pageup", "pagedown", "up", "down", "left",
        "right", "printscreen", "menu", "win", "cmd",
    }
)  # fmt: skip


class MouseInput(ctypes.Structure):
    _fields_ = (
        ("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t),
    )  # fmt: skip


class KeyboardInput(ctypes.Structure):
    _fields_ = (
        ("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16), ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t),
    )  # fmt: skip


class _InputUnion(ctypes.Union):
    _fields_ = (("mi", MouseInput), ("ki", KeyboardInput))


class Input(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", ctypes.c_uint32), ("u", _InputUnion))


class Point(ctypes.Structure):
    _fields_ = (("x", ctypes.c_int32), ("y", ctypes.c_int32))


def powershell_path() -> str:
    """Windows PowerShell by its full path, so a planted copy on PATH is never started."""
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def load_user32() -> Any:
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    # Window handles are pointer-sized; the ctypes default of int would truncate them.
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetForegroundWindow.argtypes = []
    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_int16
    user32.VkKeyScanW.argtypes = [ctypes.c_wchar]
    user32.VkKeyScanW.restype = ctypes.c_int16
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SendInput.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
    user32.SendInput.restype = ctypes.c_uint32
    return user32


def enable_dpi_awareness() -> str:
    """Request physical pixels and report the outcome. Must run before any other GUI call."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        setter = user32.SetProcessDpiAwarenessContext
        setter.argtypes = [ctypes.c_void_p]
        if setter(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        result = ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
        # E_ACCESSDENIED means awareness was already fixed, e.g. by the manifest.
        if result == 0:
            return "per-monitor"
        if result & 0xFFFFFFFF == 0x80070005:
            return "already-configured"
    except (AttributeError, OSError):
        pass
    try:
        if ctypes.WinDLL("user32").SetProcessDPIAware():  # type: ignore[attr-defined]
            return "system"
    except (AttributeError, OSError):
        pass
    return "unknown"


class Win32Input:
    name = "win32"

    def __init__(self, user32: Any = None) -> None:
        self._user32 = user32 or load_user32()

    def _send(self, *events: Input) -> None:
        array = (Input * len(events))(*events)
        sent = self._user32.SendInput(len(events), array, ctypes.sizeof(Input))
        if sent != len(events):
            raise PlatformError(
                "Windows blocked the input. The focused window may be running as administrator."
            )

    @staticmethod
    def _mouse(flags: int, data: int = 0) -> Input:
        event = Input(type=INPUT_MOUSE)
        event.mi = MouseInput(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
        return event

    @staticmethod
    def _keyboard(vk: int, scan: int, flags: int) -> Input:
        event = Input(type=INPUT_KEYBOARD)
        event.ki = KeyboardInput(vk, scan, flags, 0, 0)
        return event

    def move(self, x: int, y: int) -> None:
        if not self._user32.SetCursorPos(x, y):
            raise PlatformError("Windows refused to move the pointer (is the screen locked?).")

    def drag_move(self, x: int, y: int, button: str) -> None:
        self.move(x, y)

    def _flags(self, button: str) -> tuple[int, int]:
        # SendInput speaks of physical buttons, which a left-handed setup swaps.
        if self._user32.GetSystemMetrics(SM_SWAPBUTTON):
            button = "right" if button == "left" else "left"
        return BUTTON_FLAGS[button]

    def button_down(self, button: str) -> None:
        self._send(self._mouse(self._flags(button)[0]))

    def button_up(self, button: str) -> None:
        self._send(self._mouse(self._flags(button)[1]))

    def click(self, button: str, count: int) -> None:
        for index in range(count):
            if index:
                time.sleep(0.05)
            self.button_down(button)
            time.sleep(0.02)
            self.button_up(button)

    def scroll(self, dx: int, dy: int) -> None:
        if dy:
            self._send(self._mouse(MOUSEEVENTF_WHEEL, dy * WHEEL_DELTA))
        if dx:
            self._send(self._mouse(MOUSEEVENTF_HWHEEL, dx * WHEEL_DELTA))

    def _virtual_key(self, key: str) -> tuple[int, int]:
        if key in VIRTUAL_KEYS:
            return VIRTUAL_KEYS[key], KEYEVENTF_EXTENDEDKEY if key in EXTENDED_KEYS else 0
        code = self._user32.VkKeyScanW(key)
        if code == -1:
            raise PlatformError(f"The current keyboard layout has no key for {key!r}.")
        return code & 0xFF, 0

    def key_down(self, key: str) -> None:
        vk, flags = self._virtual_key(key)
        self._send(self._keyboard(vk, 0, flags))

    def key_up(self, key: str) -> None:
        vk, flags = self._virtual_key(key)
        self._send(self._keyboard(vk, 0, flags | KEYEVENTF_KEYUP))

    def type_text(self, text: str) -> None:
        """Layout-independent Unicode typing, including emoji (surrogate pairs)."""
        for char in text:
            if char in "\n\t":
                key = "enter" if char == "\n" else "tab"
                self.key_down(key)
                self.key_up(key)
                continue
            encoded = char.encode("utf-16-le")
            units = [
                int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)
            ]
            self._send(
                *(self._keyboard(0, unit, KEYEVENTF_UNICODE) for unit in units),
                *(
                    self._keyboard(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
                    for unit in units
                ),
            )


class Win32Probe:
    name = "win32"

    def __init__(self, user32: Any = None) -> None:
        self._user32 = user32 or load_user32()

        # Discard taps from before this desktop session.
        self._user32.GetAsyncKeyState(VK_ESCAPE)

    def cursor(self) -> tuple[int, int] | None:
        point = Point()
        if not self._user32.GetCursorPos(ctypes.byref(point)):
            return None
        return point.x, point.y

    def escape_down(self) -> bool:
        return bool(self._user32.GetAsyncKeyState(VK_ESCAPE) & 0x8001)


class Win32Windows:
    name = "win32"

    def __init__(self, user32: Any = None, kernel32: Any = None) -> None:
        self._user32 = user32 or load_user32()
        if kernel32 is None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.QueryFullProcessImageNameW.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_void_p,
            ]  # fmt: skip
        self._kernel32 = kernel32

    def foreground(self) -> WindowInfo | None:
        handle = self._user32.GetForegroundWindow()
        if not handle:
            return None
        title = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(handle, title, 512)
        return WindowInfo(title.value, self._process_name(handle), str(handle))

    def _process_name(self, handle: int) -> str:
        pid = ctypes.c_uint32()
        self._user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        process = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid.value)
        if not process:
            return ""
        try:
            path = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint32(1024)
            if not self._kernel32.QueryFullProcessImageNameW(
                process, 0, path, ctypes.byref(size)
            ):
                return ""
            return path.value.replace("/", "\\").rsplit("\\", 1)[-1]
        finally:
            self._kernel32.CloseHandle(process)

    def activate(self, window: WindowInfo) -> bool:
        if not window.handle:
            return False
        handle = int(window.handle)
        if not self._user32.IsWindow(handle):
            return False
        if self._user32.IsIconic(handle):
            self._user32.ShowWindow(handle, 9)  # SW_RESTORE
        if not self._user32.SetForegroundWindow(handle):
            # Windows only lets the process that got the last input event change focus.
            # A zero-distance mouse move makes that this process, without side effects.
            nudge = Win32Input._mouse(0x0001)
            self._user32.SendInput(1, ctypes.byref(nudge), ctypes.sizeof(Input))
            self._user32.SetForegroundWindow(handle)
        return wait_until(lambda: self._user32.GetForegroundWindow() == handle)
