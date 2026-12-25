"""On-screen highlight for guide mode.

Runs as its own process because Tk must own the main thread, which on macOS is not
negotiable. The highlight is four thin bars around the target rather than one
transparent window, so it never covers the target or swallows a click on it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from glidepilot.actions import Action
from glidepilot.geometry import ScreenRegion

COLOR = "#ffb000"
INK = "#1c1500"
THICKNESS = 5


def target_rectangle(region: ScreenRegion, action: Action) -> tuple[int, int, int, int] | None:
    """Rectangle (left, top, right, bottom) in input coordinates to draw around the target."""
    if action.box:
        left, top = region.to_input(action.box[0], action.box[1])
        right, bottom = region.to_input(action.box[2], action.box[3])
        margin = 6
    elif action.x is not None and action.y is not None:
        left, top = right, bottom = region.to_input(action.x, action.y)
        margin = 32
    else:
        return None
    return left - margin, top - margin, right + margin, bottom + margin


class Overlay:
    """Shows at most one highlight. Does nothing when Tk is not installed."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None

    def show(self, region: ScreenRegion, action: Action) -> None:
        self.hide()
        rectangle = target_rectangle(region, action)
        if rectangle is None:
            return
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        label = action.reason or action.describe()
        command = [
            sys.executable,
            "-m",
            "glidepilot.platform.overlay",
            *map(str, rectangle),
            label,
        ]
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )

    def hide(self) -> None:
        """Returns once the highlight is gone, so it cannot appear in a screenshot."""
        process, self._process = self._process, None
        if process is None:
            return
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if process.stdin:
            process.stdin.close()


def main(argv: list[str]) -> int:
    left, top, right, bottom = map(int, argv[:4])
    label = argv[4]
    if sys.platform == "win32":
        from glidepilot.platform.win32 import enable_dpi_awareness

        enable_dpi_awareness()
    try:
        import tkinter
    except ImportError:
        return 1

    root = tkinter.Tk()
    root.withdraw()

    def window(x: int, y: int, width: int, height: int) -> tkinter.Toplevel:
        top_level = tkinter.Toplevel(root, bg=COLOR)
        top_level.overrideredirect(True)
        top_level.attributes("-topmost", True)
        top_level.geometry(f"{max(width, 1)}x{max(height, 1)}{x:+d}{y:+d}")
        return top_level

    t = THICKNESS
    window(left - t, top - t, right - left + 2 * t, t)
    window(left - t, bottom, right - left + 2 * t, t)
    window(left - t, top, t, bottom - top)
    window(right, top, t, bottom - top)

    note = tkinter.Toplevel(root, bg=COLOR)
    note.overrideredirect(True)
    note.attributes("-topmost", True)
    tkinter.Label(
        note, text=label, bg=COLOR, fg=INK, padx=12, pady=8, wraplength=360, justify="left",
        font=("TkDefaultFont", 12, "bold"),
    ).pack()  # fmt: skip
    note.update_idletasks()
    height = note.winfo_reqheight()
    below = bottom + t + 8
    y = below if below + height < root.winfo_screenheight() or top - height - 13 < 0 else (
        top - t - 8 - height
    )  # fmt: skip
    x = max(min(left - t, root.winfo_screenwidth() - note.winfo_reqwidth() - 8), 0)
    note.geometry(f"{x:+d}{y:+d}")

    def exit_with_parent() -> None:
        # The parent holds our stdin open; end of file means it is gone.
        sys.stdin.buffer.read()
        os._exit(0)  # Tk must not be touched from this thread

    threading.Thread(target=exit_with_parent, daemon=True).start()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
