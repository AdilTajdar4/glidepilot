"""Input backend for macOS and Linux (X11) built on PyAutoGUI."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time

from glidepilot.platform.base import PlatformError
from glidepilot.platform.capture import INSTALL_HINT

_MAC_KEYS = {"alt": "option", "cmd": "command", "win": "command"}
_OTHER_KEYS = {"cmd": "winleft", "win": "winleft", "menu": "apps"}


class PyAutoGuiInput:
    name = "pyautogui"

    def __init__(self) -> None:
        try:
            import pyautogui
        except ImportError as error:
            raise PlatformError(f"PyAutoGUI is not installed. {INSTALL_HINT}") from error
        except SystemExit as error:  # raised by a PyAutoGUI dependency when Tk is missing
            raise PlatformError(
                "PyAutoGUI needs Tk. Run: sudo apt install python3-tk"
            ) from error
        except Exception as error:  # Xlib raises its own types when there is no display
            hint = " Run: touch ~/.Xauthority" if ".Xauthority" in str(error) else ""
            raise PlatformError(f"Cannot control this desktop: {error}.{hint}") from error
        # GlidePilot has its own takeover detection, which unlike FAILSAFE does not
        # fire when the agent itself has a reason to click in a corner.
        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0
        self._gui = pyautogui
        self._xdotool = None if sys.platform == "darwin" else shutil.which("xdotool")
        self._keys = _MAC_KEYS if sys.platform == "darwin" else _OTHER_KEYS

    def move(self, x: int, y: int) -> None:
        self._gui.moveTo(x, y)

    def drag_move(self, x: int, y: int, button: str) -> None:
        # macOS distinguishes "moved" from "dragged" events.
        self._gui.dragTo(x, y, button=button, mouseDownUp=False)

    def button_down(self, button: str) -> None:
        self._gui.mouseDown(button=button)

    def button_up(self, button: str) -> None:
        self._gui.mouseUp(button=button)

    def click(self, button: str, count: int) -> None:
        self._gui.click(button=button, clicks=count, interval=0.05)

    def scroll(self, dx: int, dy: int) -> None:
        if dy:
            self._gui.scroll(dy)
        if dx:
            self._gui.hscroll(dx)

    def key_down(self, key: str) -> None:
        self._gui.keyDown(self._keys.get(key, key))

    def key_up(self, key: str) -> None:
        self._gui.keyUp(self._keys.get(key, key))

    def type_text(self, text: str) -> None:
        if not text.isascii():
            # PyAutoGUI skips these silently, and xdotool drops some of them.
            self._paste(text)
        elif self._xdotool:
            # PyAutoGUI types "<" as ">" on X11.
            done = subprocess.run(
                [self._xdotool, "type", "--delay", "4", "--", text], check=False
            )
            if done.returncode:
                raise PlatformError("xdotool could not type the text.")
        elif text == "<" and sys.platform != "darwin":
            self._paste(text)
        else:
            self._gui.write(text)

    def _paste(self, text: str) -> None:
        import pyperclip

        modifier = "cmd" if sys.platform == "darwin" else "ctrl"
        try:
            previous = pyperclip.paste()
            pyperclip.copy(text)
        except pyperclip.PyperclipException as error:
            raise PlatformError(
                "Typing accented or non-Latin text needs a clipboard tool. "
                "On Linux run: sudo apt install xclip"
            ) from error
        try:
            time.sleep(0.05)
            self.key_down(modifier)
            self.key_down("v")
            self.key_up("v")
            self.key_up(modifier)
            time.sleep(0.25)  # let the app read the clipboard before it is restored
        finally:
            pyperclip.copy(previous)
