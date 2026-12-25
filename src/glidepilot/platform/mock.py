"""An in-memory desktop for tests: a tiny notes app that really reacts to input events.

It draws itself into RGB frames, so capture, encoding, coordinate mapping, input and the
agent loop all run unmodified on top of it.
"""

from __future__ import annotations

import threading

from glidepilot.geometry import ScreenRegion
from glidepilot.platform.base import Desktop, Frame, WindowInfo

Rect = tuple[int, int, int, int]


class MockDesktop:
    """Implements capture, input, probe and windows. Layout is in input units.

    ``scale`` is physical pixels per input unit, as on a Retina display.
    """

    name = "mock"
    TEXT: Rect = (40, 80, 560, 300)
    SAVE: Rect = (40, 20, 140, 60)
    SEND: Rect = (160, 20, 260, 60)

    def __init__(self, width: int = 640, height: int = 360, scale: int = 1,
                 origin: tuple[int, int] = (0, 0)) -> None:  # fmt: skip
        self.region = ScreenRegion(origin[0], origin[1], width, height)
        self.scale = scale
        self.position = (origin[0] + width // 2, origin[1] + height // 2)
        self.window: WindowInfo | None = WindowInfo("Notes", "notes", "1")
        self.background = (30, 60, 90)
        self.events: list[tuple[object, ...]] = []
        self.focused = False
        self.text = ""
        self.saved: str | None = None
        self.sent: str | None = None
        self.escape = False
        self.held: set[str] = set()
        self.activations = 0
        self._lock = threading.RLock()

    def desktop(self) -> Desktop:
        return Desktop(self, self, self, self)

    # Capture

    def grab(self) -> Frame:
        with self._lock:
            width, height = self.region.width * self.scale, self.region.height * self.scale
            rows = [bytearray(bytes(self.background) * width) for _ in range(height)]
            self._fill(rows, self.TEXT, (255, 255, 255) if self.focused else (225, 225, 225))
            self._fill(
                rows, self.SAVE, (0, 140, 0) if self.saved is not None else (160, 160, 160)
            )
            self._fill(
                rows, self.SEND, (0, 0, 160) if self.sent is not None else (160, 160, 160)
            )
            for index in range(min(len(self.text), 50)):
                left = 50 + index * 10
                self._fill(rows, (left, 100, left + 6, 112), (0, 0, 0))
            return Frame(width, height, b"".join(rows), self.region)

    def _fill(self, rows: list[bytearray], rect: Rect, color: tuple[int, int, int]) -> None:
        left, top, right, bottom = (v * self.scale for v in rect)
        for row in rows[top:bottom]:
            row[left * 3 : right * 3] = bytes(color) * (right - left)

    # Input

    def move(self, x: int, y: int) -> None:
        self.events.append(("move", x, y))
        self.position = (x, y)

    def drag_move(self, x: int, y: int, button: str) -> None:
        self.events.append(("drag", x, y))
        self.position = (x, y)

    def button_down(self, button: str) -> None:
        self.events.append(("button_down", button))
        self.held.add(f"mouse-{button}")

    def button_up(self, button: str) -> None:
        self.events.append(("button_up", button))
        self.held.discard(f"mouse-{button}")

    def click(self, button: str, count: int) -> None:
        with self._lock:
            self.events.append(("click", button, count))
            if button != "left":
                return
            self.focused = self._inside(self.TEXT)
            if self._inside(self.SAVE):
                self.saved = self.text
            if self._inside(self.SEND):
                self.sent = self.text

    def _inside(self, rect: Rect) -> bool:
        x, y = self.position[0] - self.region.left, self.position[1] - self.region.top
        return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]

    def scroll(self, dx: int, dy: int) -> None:
        self.events.append(("scroll", dx, dy))

    def key_down(self, key: str) -> None:
        self.events.append(("key_down", key))
        self.held.add(key)
        if key == "backspace" and self.focused:
            self.text = self.text[:-1]

    def key_up(self, key: str) -> None:
        self.events.append(("key_up", key))
        self.held.discard(key)

    def type_text(self, text: str) -> None:
        with self._lock:
            self.events.append(("type", text))
            if self.focused:
                self.text += text

    # Probe

    def cursor(self) -> tuple[int, int] | None:
        return self.position

    def escape_down(self) -> bool:
        return self.escape

    # Windows

    def foreground(self) -> WindowInfo | None:
        return self.window

    def activate(self, window: WindowInfo) -> bool:
        self.activations += 1
        self.window = window
        return True
