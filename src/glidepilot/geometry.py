"""Mapping between model coordinates, screenshot pixels and the input space.

Three spaces are involved:

* model space: ``0..1000`` on both axes, independent of any resolution;
* image space: pixels of the (possibly downscaled) screenshot sent to the model;
* input space: the units the OS uses for the cursor. Physical pixels on Windows
  (the process opts in to per-monitor DPI awareness) and on X11, points on macOS.

``ScreenRegion`` describes the captured monitor in *input space*, so mapping a
model coordinate never needs to know the DPI scale or how much the screenshot
was shrunk.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

NORM_MAX = 1000


@dataclass(frozen=True)
class ScreenRegion:
    left: int
    top: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width < 1 or self.height < 1:
            raise ValueError(f"screen region must not be empty, got {self.width}x{self.height}")

    def to_input(self, x: float, y: float) -> tuple[int, int]:
        """Map normalized coordinates to a point that is always inside the region."""
        for value in (x, y):
            if not 0 <= value <= NORM_MAX:
                raise ValueError(f"normalized coordinate {value} is outside 0..{NORM_MAX}")
        return (
            self.left + round(x / NORM_MAX * (self.width - 1)),
            self.top + round(y / NORM_MAX * (self.height - 1)),
        )

    def to_normalized(self, px: float, py: float) -> tuple[float, float]:
        nx = (px - self.left) / max(self.width - 1, 1) * NORM_MAX
        ny = (py - self.top) / max(self.height - 1, 1) * NORM_MAX
        return min(max(nx, 0.0), NORM_MAX), min(max(ny, 0.0), NORM_MAX)


def fit_within(width: int, height: int, max_side: int) -> tuple[int, int]:
    """Largest aspect-preserving size whose longest side is at most ``max_side``."""
    scale = min(1.0, max_side / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def fit_patches(
    width: int, height: int, max_side: int, max_patches: int, patch: int = 28
) -> tuple[int, int]:
    """Largest aspect-preserving size within an edge limit and a visual-token limit.

    Vision APIs silently shrink images over their limits, which shifts every pixel
    coordinate in the reply. Sending an image that already fits avoids that.
    """

    def fits(w: int, h: int) -> bool:
        cols, rows = math.ceil(w / patch), math.ceil(h / patch)
        return max(cols, rows) * patch <= max_side and cols * rows <= max_patches

    if fits(width, height):
        return width, height
    if height > width:
        h, w = fit_patches(height, width, max_side, max_patches, patch)
        return w, h
    aspect = width / height
    low, high = 1, width
    while low + 1 < high:
        mid = (low + high) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            low = mid
        else:
            high = mid
    return low, max(round(low / aspect), 1)


def snap_to_patch(width: int, height: int, patch: int = 28) -> tuple[int, int]:
    """Round both sides to a multiple of ``patch``.

    Qwen2.5-VL reports pixels of its internally resized image, whose sides are
    multiples of 28. Sending such a size makes the internal resize a no-op.
    """
    return max(patch, round(width / patch) * patch), max(patch, round(height / patch) * patch)
