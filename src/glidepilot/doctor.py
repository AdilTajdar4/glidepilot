"""Checks that this computer can be seen and controlled, and that the model answers."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import platform
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass

from glidepilot.config import Config, ConfigError, config_path
from glidepilot.platform.base import Desktop, Frame, PlatformError, os_name
from glidepilot.platform.desktop import open_desktop
from glidepilot.providers import ProviderError, create_provider

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass(frozen=True)
class Check:
    level: str
    name: str
    detail: str


def run_checks(
    config: Config, opener: Callable[[int, str], Desktop] = open_desktop
) -> list[Check]:
    checks = [
        Check(
            OK,
            "System",
            f"{os_name()} {platform.release()}, Python {platform.python_version()}",
        )
    ]
    desktop = None
    try:
        desktop = opener(config.monitor, config.input_backend)
    except PlatformError as error:
        checks.append(Check(FAIL, "Desktop", str(error)))
    if desktop:
        checks += _desktop_checks(desktop)
    if sys.platform == "darwin":
        checks += _mac_permissions()
    if importlib.util.find_spec("tkinter") is None:
        checks.append(
            Check(
                WARN,
                "Guide overlay",
                "Tk is missing, so guide mode only highlights in the web UI",
            )
        )
    else:
        checks.append(Check(OK, "Guide overlay", "available"))
    checks.append(_provider_check(config))
    path = config_path()
    checks.append(
        Check(OK, "Settings", str(path) if path.exists() else f"defaults (no {path})")
    )
    return checks


def _desktop_checks(desktop: Desktop) -> list[Check]:
    checks = []
    try:
        frame = desktop.capture.grab()
        scale = frame.width / frame.region.width
        detail = f"{frame.width}x{frame.height} through {desktop.capture.name}"
        if abs(scale - 1) > 0.01:
            detail += f", {scale:g} pixels per input unit"
        if is_blank(frame):
            checks.append(Check(FAIL, "Screen", f"{detail}, but the picture is one flat color"))
        else:
            checks.append(Check(OK, "Screen", detail))
    except PlatformError as error:
        checks.append(Check(FAIL, "Screen", str(error)))

    position = desktop.probe.cursor()
    if position is None:
        checks.append(Check(FAIL, "Input", "the pointer position cannot be read"))
    else:
        checks.append(
            Check(OK, "Input", f"{desktop.input.name}, pointer at {position[0]}, {position[1]}")
        )
    desktop.probe.escape_down()
    checks.append(
        Check(
            OK, "Emergency stop", f"double Esc and mouse takeover through {desktop.probe.name}"
        )
    )

    window = desktop.windows.foreground()
    if window:
        checks.append(
            Check(OK, "Focused window", f"{window.title or '(untitled)'} [{window.app or '?'}]")
        )
    else:
        hint = ""
        if desktop.windows.name == "xdotool" and not shutil.which("xdotool"):
            hint = " Install it with: sudo apt install xdotool"
        checks.append(
            Check(
                WARN,
                "Focused window",
                "unknown, so every Enter key will need your approval." + hint,
            )
        )
    if desktop.windows.name == "xdotool" and not any(
        shutil.which(tool) for tool in ("xclip", "xsel")
    ):
        checks.append(
            Check(WARN, "Typing", "accented and non-Latin letters need: sudo apt install xclip")
        )
    return checks


def is_blank(frame: Frame) -> bool:
    return frame.rgb.count(frame.rgb[:3]) * 3 >= len(frame.rgb) * 0.9999


def _mac_permissions() -> list[Check]:
    services = ctypes.CDLL(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
    )
    services.AXIsProcessTrusted.restype = ctypes.c_bool
    services.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
    where = "System Settings > Privacy & Security >"
    checks = []
    for allowed, name in (
        (services.CGPreflightScreenCaptureAccess(), "Screen Recording"),
        (services.AXIsProcessTrusted(), "Accessibility"),
    ):
        if allowed:
            checks.append(Check(OK, f"{name} permission", "granted"))
        else:
            detail = f"allow your terminal app in {where} {name}, then restart it"
            checks.append(Check(FAIL, f"{name} permission", detail))
    return checks


def _provider_check(config: Config) -> Check:
    try:
        return Check(OK, "Model", create_provider(config).check())
    except (ProviderError, ConfigError) as error:
        return Check(FAIL, "Model", str(error))


def print_report(checks: list[Check]) -> int:
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and sys.platform != "win32"
    codes = {OK: "32", WARN: "33", FAIL: "31"}
    for check in checks:
        tag = f"[{check.level:^4}]"
        if color:
            tag = f"\033[{codes[check.level]}m{tag}\033[0m"
        print(f"{tag} {check.name}: {check.detail}")
    failed = sum(c.level == FAIL for c in checks)
    print()
    print(
        "Ready to glide."
        if not failed
        else f"{failed} problem(s) to fix before GlidePilot can work."
    )
    return 1 if failed else 0
