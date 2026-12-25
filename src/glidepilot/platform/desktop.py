"""Picks the right backends for this computer and executes actions on them."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext

from glidepilot.actions import POINTER_ACTIONS, Action
from glidepilot.geometry import ScreenRegion
from glidepilot.platform.base import Desktop, InputBackend, PlatformError
from glidepilot.platform.capture import open_capture
from glidepilot.safety import TakeoverMonitor


def open_desktop(monitor: int = 1, input_backend: str = "auto") -> Desktop:
    """Open the real desktop or raise ``PlatformError`` with a fix the user can apply."""
    if sys.platform == "win32":
        from glidepilot.platform import win32

        win32.enable_dpi_awareness()
        backend: InputBackend
        if input_backend == "pyautogui":
            from glidepilot.platform.pointer import PyAutoGuiInput

            backend = PyAutoGuiInput()
        else:
            # Preferred over PyAutoGUI: types any Unicode text and reaches every monitor.
            backend = win32.Win32Input()
        return Desktop(open_capture(monitor), backend, win32.Win32Probe(), win32.Win32Windows())

    if sys.platform == "darwin":
        from glidepilot.platform.pointer import PyAutoGuiInput
        from glidepilot.platform.probe import MacProbe
        from glidepilot.platform.window import MacWindows

        return Desktop(open_capture(monitor), PyAutoGuiInput(), MacProbe(), MacWindows())

    if not os.environ.get("DISPLAY"):
        raise PlatformError("No X11 display found. GlidePilot needs a graphical X11 session.")
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        raise PlatformError(
            "This is a Wayland session, which blocks screen control. "
            'Choose an "Xorg" or "X11" session on the login screen.'
        )
    from glidepilot.platform.pointer import PyAutoGuiInput
    from glidepilot.platform.probe import X11Probe
    from glidepilot.platform.window import XdotoolWindows

    return Desktop(open_capture(monitor), PyAutoGuiInput(), X11Probe(), XdotoolWindows())


class DesktopController:
    """Turns validated actions into input events.

    ``checkpoint`` is called before every event and raises when the run is stopped, so a
    stop lands in the middle of a long text or drag. Held buttons and keys are always
    released.
    """

    def __init__(
        self,
        backend: InputBackend,
        checkpoint: Callable[[], None],
        monitor: TakeoverMonitor | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        type_interval: float = 0.012,
    ) -> None:
        self._input = backend
        self._check = checkpoint
        self._monitor = monitor
        self._sleep = sleep
        self._type_interval = type_interval

    def execute(self, action: Action, region: ScreenRegion) -> None:
        self._check()
        if action.type in POINTER_ACTIONS or (action.type == "scroll" and action.x is not None):
            with self._monitor.mouse_released() if self._monitor else nullcontext():
                self._pointer(action, region)
        elif action.type == "scroll":
            self._scroll(action)
        elif action.type == "type":
            self._type(action.text)
        elif action.type in ("press_key", "hotkey"):
            escape = self._monitor and "esc" in action.keys
            with self._monitor.own_escape() if self._monitor and escape else nullcontext():
                self._press(action.keys)
        else:
            raise PlatformError(f"{action.type} is not an input action")

    def _pointer(self, action: Action, region: ScreenRegion) -> None:
        if action.x is None or action.y is None:
            raise PlatformError(f"{action.type} needs coordinates")
        x, y = region.to_input(action.x, action.y)
        self._input.move(x, y)
        self._sleep(0.05)  # hover effects can change what is under the pointer
        self._check()
        if action.type == "click":
            self._input.click("left", 1)
        elif action.type == "double_click":
            self._input.click("left", 2)
        elif action.type == "right_click":
            self._input.click("right", 1)
        elif action.type == "scroll":
            self._scroll(action)
        elif action.type == "drag":
            if action.x2 is None or action.y2 is None:
                raise PlatformError("drag needs an end point")
            self._drag((x, y), region.to_input(action.x2, action.y2))

    def _drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        steps = 20
        self._input.button_down("left")
        try:
            for step in range(1, steps + 1):
                self._check()
                x = round(start[0] + (end[0] - start[0]) * step / steps)
                y = round(start[1] + (end[1] - start[1]) * step / steps)
                self._input.drag_move(x, y, "left")
                self._sleep(0.015)
            self._sleep(0.05)
        finally:
            self._input.button_up("left")

    def _scroll(self, action: Action) -> None:
        dx = {"left": -1, "right": 1}.get(action.direction, 0)
        dy = {"up": 1, "down": -1}.get(action.direction, 0)
        for _ in range(action.amount):
            self._check()
            self._input.scroll(dx, dy)
            self._sleep(0.02)

    def _type(self, text: str) -> None:
        for piece in split_text(text):
            self._check()
            self._input.type_text(piece)
            self._sleep(self._type_interval)

    def _press(self, keys: tuple[str, ...]) -> None:
        held: list[str] = []
        try:
            for key in keys:
                self._check()
                self._input.key_down(key)
                held.append(key)
                self._sleep(0.02)
        finally:
            for key in reversed(held):
                self._input.key_up(key)


def split_text(text: str) -> list[str]:
    """Single ASCII characters, but whole runs of other text (pasted as one piece)."""
    pieces: list[str] = []
    for char in text:
        if not char.isascii() and pieces and not pieces[-1].isascii():
            pieces[-1] += char
        else:
            pieces.append(char)
    return pieces
