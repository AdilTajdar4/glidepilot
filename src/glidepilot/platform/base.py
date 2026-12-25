"""Interfaces implemented by the real and mock desktops."""

from __future__ import annotations

import io
import struct
import sys
import zlib
from dataclasses import dataclass
from typing import Protocol

from glidepilot.geometry import ScreenRegion


class PlatformError(RuntimeError):
    """The desktop cannot be captured or controlled. The message says how to fix it."""


@dataclass(frozen=True)
class WindowInfo:
    title: str
    app: str = ""
    handle: str = ""

    def same_as(self, other: WindowInfo | None) -> bool:
        if other is None:
            return False
        if self.handle and other.handle:
            return self.handle == other.handle
        return (self.title, self.app) == (other.title, other.app)


@dataclass(frozen=True)
class EncodedImage:
    data: bytes
    mime: str
    width: int
    height: int


@dataclass(frozen=True)
class Frame:
    """One screenshot. ``region`` is the captured monitor in input coordinates."""

    width: int
    height: int
    rgb: bytes
    region: ScreenRegion

    def __post_init__(self) -> None:
        if len(self.rgb) != self.width * self.height * 3:
            raise ValueError("RGB buffer does not match the frame size")

    def encode(self, size: tuple[int, int], quality: int = 82) -> EncodedImage:
        """Resize to ``size`` and compress: JPEG with Pillow, otherwise PNG."""
        width, height = size
        try:
            from PIL import Image
        except ImportError:
            rgb = resize_nearest(self.rgb, self.width, self.height, width, height)
            return EncodedImage(encode_png(rgb, width, height), "image/png", width, height)
        image = Image.frombytes("RGB", (self.width, self.height), self.rgb)
        if size != image.size:
            image = image.resize(size, Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality)
        return EncodedImage(buffer.getvalue(), "image/jpeg", width, height)

    def patch(self, x: float, y: float, radius: int = 40) -> bytes:
        """RGB pixels around a normalized point, to notice that the screen changed."""
        cx = round(x / 1000 * (self.width - 1))
        cy = round(y / 1000 * (self.height - 1))
        left, right = max(cx - radius, 0), min(cx + radius, self.width)
        rows = range(max(cy - radius, 0), min(cy + radius, self.height))
        stride = self.width * 3
        return b"".join(self.rgb[r * stride + left * 3 : r * stride + right * 3] for r in rows)


def resize_nearest(rgb: bytes, width: int, height: int, new_w: int, new_h: int) -> bytes:
    if (width, height) == (new_w, new_h):
        return rgb
    columns = [(c * width // new_w) * 3 for c in range(new_w)]
    out = bytearray()
    for row in range(new_h):
        start = (row * height // new_h) * width * 3
        line = rgb[start : start + width * 3]
        for c in columns:
            out += line[c : c + 3]
    return bytes(out)


def encode_png(rgb: bytes, width: int, height: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    stride = width * 3
    raw = b"".join(b"\0" + rgb[y * stride : (y + 1) * stride] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


class Capture(Protocol):
    name: str

    def grab(self) -> Frame: ...


class InputBackend(Protocol):
    """Primitive input events. ``DesktopController`` composes them into actions."""

    name: str

    def move(self, x: int, y: int) -> None: ...
    def drag_move(self, x: int, y: int, button: str) -> None: ...
    def button_down(self, button: str) -> None: ...
    def button_up(self, button: str) -> None: ...
    def click(self, button: str, count: int) -> None: ...
    def scroll(self, dx: int, dy: int) -> None: ...
    def key_down(self, key: str) -> None: ...
    def key_up(self, key: str) -> None: ...
    def type_text(self, text: str) -> None: ...


class UserProbe(Protocol):
    """Reads physical input state for takeover and double-Esc detection."""

    name: str

    def cursor(self) -> tuple[int, int] | None: ...
    def escape_down(self) -> bool: ...


class Windows(Protocol):
    name: str

    def foreground(self) -> WindowInfo | None: ...
    def activate(self, window: WindowInfo) -> bool: ...


@dataclass
class Desktop:
    capture: Capture
    input: InputBackend
    probe: UserProbe
    windows: Windows


def os_name() -> str:
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")
