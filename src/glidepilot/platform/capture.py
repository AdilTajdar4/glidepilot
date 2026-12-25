"""Screen capture through mss, falling back to Pillow's ImageGrab."""

from __future__ import annotations

import sys
import threading

from glidepilot.geometry import ScreenRegion
from glidepilot.platform.base import Capture, Frame, PlatformError

INSTALL_HINT = 'Install desktop support with: pip install "glidepilot[desktop]"'


class MssCapture:
    """Fast capture. ``monitor`` is 1-based; 1 is the primary monitor."""

    name = "mss"

    def __init__(self, monitor: int = 1) -> None:
        import mss

        self._factory = getattr(mss, "MSS", None) or mss.mss
        self._monitor = monitor
        # mss keeps thread-bound OS handles, so each grab opens its own instance.
        self._lock = threading.Lock()

    def grab(self) -> Frame:
        try:
            with self._lock, self._factory() as screen:
                monitors = screen.monitors[1:]
                if not 1 <= self._monitor <= len(monitors):
                    raise PlatformError(
                        f"Monitor {self._monitor} does not exist; found {len(monitors)}."
                    )
                area = monitors[self._monitor - 1]
                shot = screen.grab(area)
                region = ScreenRegion(area["left"], area["top"], area["width"], area["height"])
                return Frame(shot.width, shot.height, bytes(shot.rgb), region)
        except PlatformError:
            raise
        except Exception as error:
            raise PlatformError(f"Screen capture failed: {error}") from error


class PillowCapture:
    """Primary monitor only."""

    name = "pillow"

    def __init__(self) -> None:
        from PIL import ImageGrab

        self._grab = ImageGrab.grab

    def grab(self) -> Frame:
        try:
            image = self._grab().convert("RGB")
        except Exception as error:
            raise PlatformError(f"Screen capture failed: {error}") from error
        width, height = image.size
        if sys.platform == "darwin":
            # Retina screenshots have more pixels than the cursor has points.
            import pyautogui

            points = pyautogui.size()
            region = ScreenRegion(0, 0, points[0], points[1])
        else:
            region = ScreenRegion(0, 0, width, height)
        return Frame(width, height, image.tobytes(), region)


def open_capture(monitor: int = 1) -> Capture:
    problems = []
    try:
        return MssCapture(monitor)
    except Exception as error:
        problems.append(f"mss: {error}")
    if monitor == 1:
        try:
            return PillowCapture()
        except Exception as error:
            problems.append(f"Pillow: {error}")
    raise PlatformError(f"No screen capture backend ({'; '.join(problems)}). {INSTALL_HINT}")
