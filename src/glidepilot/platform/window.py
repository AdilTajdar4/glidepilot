"""Which window has the focus, on macOS and X11."""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from collections.abc import Callable

from glidepilot.platform.base import WindowInfo


def _run(command: list[str]) -> str | None:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.rstrip("\n") if done.returncode == 0 else None


def wait_until(condition: Callable[[], bool], timeout: float = 1.5) -> bool:
    """Window managers change the focus asynchronously."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.03)
    return True


class XdotoolWindows:
    """X11 through xdotool. Without it the focused window is reported as unknown."""

    name = "xdotool"

    def __init__(self) -> None:
        self.available = shutil.which("xdotool") is not None

    def foreground(self) -> WindowInfo | None:
        handle = _run(["xdotool", "getactivewindow"]) if self.available else None
        if not handle:
            return None
        title = _run(["xdotool", "getwindowname", handle]) or ""
        return WindowInfo(title, self._app(handle), handle)

    @staticmethod
    def _app(handle: str) -> str:
        name = _run(["xdotool", "getwindowclassname", handle])
        if name:
            return name
        # xdotool before 3.20210804 has no getwindowclassname.
        wm_class = re.findall(r'"([^"]*)"', _run(["xprop", "-id", handle, "WM_CLASS"]) or "")
        if wm_class:
            return str(wm_class[-1])
        pid = _run(["xdotool", "getwindowpid", handle])
        if pid and pid.isdigit():
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8") as file:
                    return file.read().strip()
            except OSError:
                pass
        return ""

    def activate(self, window: WindowInfo) -> bool:
        if not self.available or not window.handle:
            return False
        _run(["xdotool", "windowactivate", window.handle])
        return wait_until(lambda: window.same_as(self.foreground()))


_FRONT_SCRIPT = """
tell application "System Events"
    set p to first application process whose frontmost is true
    set t to ""
    try
        set t to name of front window of p
    end try
    return (name of p) & linefeed & t
end tell
"""
_ACTIVATE_SCRIPT = """
on run argv
    tell application "System Events"
        set frontmost of (first application process whose name is (item 1 of argv)) to true
    end tell
end run
"""


class MacWindows:
    """macOS through System Events. Needs the Automation permission."""

    name = "osascript"

    def foreground(self) -> WindowInfo | None:
        output = _run(["osascript", "-e", _FRONT_SCRIPT])
        if not output:
            return None
        app, _, title = output.partition("\n")
        return WindowInfo(title, app)

    def activate(self, window: WindowInfo) -> bool:
        if not window.app or _run(["osascript", "-e", _ACTIVATE_SCRIPT, window.app]) is None:
            return False

        def focused() -> bool:
            current = self.foreground()
            return current is not None and current.app == window.app

        return wait_until(focused)
