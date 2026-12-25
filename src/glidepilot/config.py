"""Settings: defaults, then ~/.glidepilot/config.json, then environment, then flags."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    provider: str = "ollama"
    language: str = "auto"
    model: str = ""
    base_url: str = ""
    api_keys: dict[str, str] = field(default_factory=dict)
    timeout: float = 300.0
    max_image_side: int = 1280
    coordinates: str = "auto"  # auto, normalized or pixel
    effort: str = ""  # Anthropic only: low, medium, high, xhigh or max
    max_steps: int = 40
    hybrid_max_steps: int = 15  # the corner widget's operator, which can also run commands
    command_timeout: float = 30.0
    tts: bool = True
    approval_timeout: float = 600.0
    start_delay: float = 1.5
    settle_delay: float = 0.7
    takeover_distance: int = 60
    monitor: int = 1
    input_backend: str = "auto"
    overlay: bool = True

    def validate(self) -> None:
        checks = (
            (1 <= self.max_steps <= 500, "max_steps must be between 1 and 500"),
            (
                1 <= self.hybrid_max_steps <= 500,
                "hybrid_max_steps must be between 1 and 500",
            ),
            (
                1 <= self.command_timeout <= 3600,
                "command_timeout must be between 1 and 3600 seconds",
            ),
            (320 <= self.max_image_side <= 4096, "max_image_side must be between 320 and 4096"),
            (self.monitor >= 1, "monitor starts at 1"),
            (5 <= self.timeout <= 3600, "timeout must be between 5 and 3600 seconds"),
            (self.approval_timeout > 0, "approval_timeout must be positive"),
            (0 <= self.start_delay <= 30, "start_delay must be between 0 and 30 seconds"),
            (0 <= self.settle_delay <= 30, "settle_delay must be between 0 and 30 seconds"),
            (self.takeover_distance >= 5, "takeover_distance must be at least 5"),
            (
                self.coordinates in ("auto", "normalized", "pixel"),
                "coordinates must be auto, normalized or pixel",
            ),
            (
                self.input_backend in ("auto", "win32", "pyautogui"),
                "input_backend must be auto, win32 or pyautogui",
            ),
        )
        for ok, message in checks:
            if not ok:
                raise ConfigError(message)


def home() -> Path:
    override = os.environ.get("GLIDEPILOT_HOME")
    return Path(override) if override else Path.home() / ".glidepilot"


def config_path() -> Path:
    return home() / "config.json"


def _coerce(name: str, value: Any, default: Any) -> Any:
    """Check a value against the type of the field's default. Strings come from env vars."""
    try:
        if isinstance(default, bool):
            if isinstance(value, bool):
                return value
            if name == "tts" and str(value).strip().lower() in ("on", "off", "yes", "no"):
                return str(value).strip().lower() in ("on", "yes")
            return {"1": True, "true": True, "0": False, "false": False}[str(value).lower()]
        if isinstance(default, int) and not isinstance(value, bool):
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            return int(value)
        if isinstance(default, float) and not isinstance(value, bool):
            return float(value)
        if isinstance(default, str) and isinstance(value, str):
            return value.strip()
        if isinstance(default, dict) and isinstance(value, dict):
            return {str(k): str(v) for k, v in value.items()}
    except (KeyError, TypeError, ValueError):
        pass
    raise ConfigError(f"invalid value for {name}: {value!r}")


def read_file() -> dict[str, Any]:
    path = config_path()
    try:
        # Windows editors like to add a byte order mark.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object")
    keys = data.get("api_keys", {})
    if not isinstance(keys, dict) or not all(isinstance(k, str) for k in keys.values()):
        raise ConfigError("Invalid API keys")
    for name, key in keys.items():
        if key.startswith("dpapi:"):
            if os.name != "nt":
                raise ConfigError("These keys require the original Windows account")
            from glidepilot.windows_keys import reveal

            try:
                keys[name] = reveal(key)
            except (ValueError, OSError) as error:
                raise ConfigError("Cannot unlock saved Windows API key") from error
    return data


def load(overrides: dict[str, Any] | None = None) -> Config:
    config = Config()
    known = {f.name for f in fields(Config)}
    data = read_file()
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"unknown settings in {config_path()}: {', '.join(unknown)}")
    environment = {
        name: os.environ[f"GLIDEPILOT_{name.upper()}"]
        for name in known - {"api_keys"}
        if os.environ.get(f"GLIDEPILOT_{name.upper()}")
    }
    flags = {k: v for k, v in (overrides or {}).items() if v is not None}
    for layer in (data, environment, flags):
        if layer.get("provider", config.provider) != config.provider:
            # A model or URL chosen for one provider is meaningless for another.
            config.model = config.base_url = ""
        for name, value in layer.items():
            setattr(config, name, _coerce(name, value, getattr(config, name)))
    config.validate()
    return config


def save(changes: dict[str, Any]) -> Path:
    """Merge ``changes`` into the config file, readable only by the current user."""
    data = {**read_file(), **changes}
    data = {k: v for k, v in data.items() if v not in ("", None, {})}
    if os.name == "nt" and data.get("api_keys"):
        from glidepilot.windows_keys import protect

        data["api_keys"] = {name: protect(key) for name, key in data["api_keys"].items()}
    path = config_path()
    private_directory(path.parent)
    temporary = path.with_suffix(".tmp")
    with open_private(temporary) as file:
        json.dump(data, file, indent=2)
        file.write("\n")
    temporary.replace(path)
    return path


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def open_private(path: Path) -> Any:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(descriptor, "w", encoding="utf-8")
