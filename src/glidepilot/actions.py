"""The action vocabulary shared by models, the safety policy and the desktop."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from glidepilot.geometry import NORM_MAX

POINTER_ACTIONS = frozenset({"click", "double_click", "right_click", "move", "drag"})
KEYBOARD_ACTIONS = frozenset({"type", "press_key", "hotkey"})
INPUT_ACTIONS = POINTER_ACTIONS | KEYBOARD_ACTIONS | {"scroll"}
CONTROL_ACTIONS = frozenset({"wait", "done", "ask_user"})
ACTION_TYPES = (
    "click", "double_click", "right_click", "move", "drag", "type",
    "press_key", "hotkey", "scroll", "wait", "done", "ask_user",
)  # fmt: skip

MAX_TEXT = 4000
MAX_WAIT_SECONDS = 30
MAX_SCROLL = 20

KEY_ALIASES = {
    "return": "enter", "escape": "esc", "control": "ctrl", "ctl": "ctrl",
    "option": "alt", "opt": "alt", "command": "cmd", "meta": "win", "super": "win",
    "windows": "win", "windowskey": "win", "winkey": "win", "del": "delete",
    "ins": "insert", "pgup": "pageup", "pgdn": "pagedown", "pagedn": "pagedown",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "spacebar": "space", "prtsc": "printscreen", "printscrn": "printscreen",
}  # fmt: skip
MODIFIERS = frozenset({"ctrl", "alt", "shift", "win", "cmd"})
NAMED_KEYS = frozenset(
    {
        "enter", "esc", "tab", "space", "backspace", "delete", "insert", "home", "end",
        "pageup", "pagedown", "up", "down", "left", "right", "capslock", "printscreen",
        "menu", *(f"f{n}" for n in range(1, 25)),
    }
)  # fmt: skip


class ActionParseError(ValueError):
    """The model reply is not one valid action. The message is fed back to the model."""


@dataclass(frozen=True)
class Action:
    type: str
    reason: str = ""
    target: str = ""
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    box: tuple[float, float, float, float] | None = None
    text: str = ""
    keys: tuple[str, ...] = ()
    direction: str = ""
    amount: int = 0
    seconds: float = 0.0
    success: bool = True
    sensitive: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Only the fields that mean something for this action type."""
        out: dict[str, Any] = {"action": self.type}
        if self.reason:
            out["reason"] = self.reason
        if self.target:
            out["target"] = self.target
        for name in ("x", "y", "x2", "y2"):
            value = getattr(self, name)
            if value is not None:
                out[name] = round(value, 1)
        if self.box:
            out["box"] = [round(v, 1) for v in self.box]
        if self.type in ("type", "done", "ask_user"):
            out["text"] = self.text
        if self.keys:
            out["keys"] = list(self.keys)
        if self.type == "scroll":
            out.update(direction=self.direction, amount=self.amount)
        if self.type == "wait":
            out["seconds"] = self.seconds
        if self.type == "done":
            out["success"] = self.success
        if self.sensitive:
            out["sensitive"] = True
        return out

    def describe(self) -> str:
        """One plain sentence for people: approvals, timelines and guide callouts."""
        target = self.target or "the current location"
        if self.type in ("click", "double_click", "right_click"):
            verb = {"click": "Click", "double_click": "Double-click"}.get(
                self.type, "Right-click"
            )
            return f"{verb} {target}"
        if self.type == "move":
            return f"Move the pointer to {target}"
        if self.type == "drag":
            return f"Drag {target}"
        if self.type == "type":
            shown = self.text if len(self.text) <= 120 else self.text[:117] + "..."
            return f"Type {json.dumps(shown, ensure_ascii=False)} into {target}"
        if self.type in ("press_key", "hotkey"):
            return f"Press {'+'.join(self.keys)} in {target}"
        if self.type == "scroll":
            return f"Scroll {self.direction} in {target}"
        if self.type == "wait":
            return f"Wait {self.seconds:g} seconds"
        return self.text


# One flat object: nested unions are poorly supported by small local models and by
# several structured-output implementations.
ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reason": {"type": "string", "description": "One short sentence: why this step."},
        "action": {"type": "string", "enum": list(ACTION_TYPES)},
        "target": {
            "type": "string",
            "description": "Visible label and kind of the UI element.",
        },
        "x": {"type": "number"},
        "y": {"type": "number"},
        "x2": {"type": "number", "description": "drag only: end x"},
        "y2": {"type": "number", "description": "drag only: end y"},
        "box": {
            "type": "array",
            "items": {"type": "number"},
            "description": "Optional bounds of the target: [left, top, right, bottom]",
        },
        "text": {"type": "string", "description": "type, done and ask_user only"},
        "keys": {"type": "array", "items": {"type": "string"}},
        "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
        "amount": {"type": "integer", "description": "scroll only: wheel notches, 1 to 20"},
        "seconds": {"type": "number", "description": "wait only"},
        "success": {"type": "boolean", "description": "done only"},
        "sensitive": {
            "type": "boolean",
            "description": "true if this sends, deletes, pays, logs in or runs a command",
        },
    },
    "required": ["reason", "action"],
    "additionalProperties": False,
}


def _variant(names: list[str], *required: str) -> dict[str, Any]:
    properties = {name: ACTION_SCHEMA["properties"][name] for name in ("reason", *required)}
    properties["action"] = {"type": "string", "enum": names}
    if "target" in required:
        properties["sensitive"] = ACTION_SCHEMA["properties"]["sensitive"]
    return {
        "type": "object",
        "properties": properties,
        "required": ["reason", "action", *required],
        "additionalProperties": False,
    }


# For local servers that turn the schema into a grammar. Small models otherwise leave
# out fields the flat schema can only call optional, such as the coordinates of a click.
VARIANT_SCHEMA: dict[str, Any] = {
    "anyOf": [
        _variant(["click", "double_click", "right_click", "move"], "target", "x", "y"),
        _variant(["drag"], "target", "x", "y", "x2", "y2"),
        _variant(["type"], "target", "text"),
        _variant(["press_key", "hotkey"], "target", "keys"),
        _variant(["scroll"], "direction", "amount"),
        _variant(["wait"], "seconds"),
        _variant(["ask_user"], "text"),
        _variant(["done"], "text", "success"),
    ]
}


def normalize_key(name: str) -> str:
    key = name if len(name) == 1 else name.strip().lower().replace(" ", "").replace("_", "")
    key = KEY_ALIASES.get(key, key)
    if key == " ":
        return "space"
    if key in MODIFIERS or key in NAMED_KEYS:
        return key
    if len(key) == 1 and key.isprintable():
        return key.lower()
    raise ActionParseError(f"unknown key {name!r}")


def extract_json_object(raw: str) -> dict[str, Any]:
    """Find the single JSON object in a model reply.

    Prose, code fences and ``<think>`` blocks around it are tolerated. Two different
    actions in one reply are not: guessing which one was meant is unsafe.
    """
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", raw, flags=re.DOTALL)
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    index = text.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(text, index)
        except (json.JSONDecodeError, RecursionError):
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict) and "action" in value and value not in found:
            found.append(value)
        index = text.find("{", end)
    if not found:
        raise ActionParseError('no JSON object with an "action" field was found in the reply')
    if len(found) > 1:
        raise ActionParseError(
            "the reply holds several actions; return exactly one JSON object"
        )
    return found[0]


def _number(data: dict[str, Any], name: str) -> float | None:
    value = data.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionParseError(f'"{name}" must be a number, got {value!r}')
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise ActionParseError(f'"{name}" must be a finite number')
    return number


def _string(data: dict[str, Any], name: str) -> str:
    value = data.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ActionParseError(f'"{name}" must be a string, got {value!r}')
    return value


def _boolean(data: dict[str, Any], name: str, default: bool) -> bool:
    value = data.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ActionParseError(f'"{name}" must be true or false, got {value!r}')
    return value


def _axis(value: float | None, name: str, size: int | None) -> float | None:
    """Validate one coordinate and return it in 0..1000.

    ``size`` is the sent image's side in pixels when the model answers in pixels.
    """
    if value is None:
        return None
    limit = size if size is not None else NORM_MAX
    if not 0 <= value <= limit:
        raise ActionParseError(f'"{name}" is {value:g} but must be between 0 and {limit}')
    if size is None:
        return value
    return min(value / max(size - 1, 1) * NORM_MAX, float(NORM_MAX))


def parse_action(raw: str, pixel_size: tuple[int, int] | None = None) -> Action:
    """Parse and strictly validate one model reply.

    ``pixel_size`` is given for models that answer in pixels of the sent image; the
    returned action is always normalized to 0..1000.
    """
    data = extract_json_object(raw)
    kind = data.get("action")
    if not isinstance(kind, str) or kind not in ACTION_TYPES:
        raise ActionParseError(
            f'"action" must be one of {", ".join(ACTION_TYPES)}, got {kind!r}'
        )

    width, height = pixel_size or (None, None)
    x = _axis(_number(data, "x"), "x", width)
    y = _axis(_number(data, "y"), "y", height)
    x2 = _axis(_number(data, "x2"), "x2", width)
    y2 = _axis(_number(data, "y2"), "y2", height)
    box = _parse_box(data.get("box"), width, height)
    target = _string(data, "target").strip()[:200]
    text = _string(data, "text")
    reason = " ".join(_string(data, "reason").split())[:400]
    sensitive = _boolean(data, "sensitive", False)

    needs_point = kind in POINTER_ACTIONS
    if needs_point and box and x is None and y is None:
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    if needs_point and (x is None or y is None):
        raise ActionParseError(f'"{kind}" needs both "x" and "y"')
    if (x is None) != (y is None):
        raise ActionParseError('"x" and "y" must be given together')
    if kind == "drag" and (x2 is None or y2 is None):
        raise ActionParseError('"drag" needs "x2" and "y2" for the end point')
    if kind in INPUT_ACTIONS and kind != "scroll" and not target:
        # The safety policy reads the target, so an unnamed target is not acceptable.
        raise ActionParseError(f'"{kind}" needs "target": the visible label of the element')

    keys: tuple[str, ...] = ()
    direction = ""
    amount = 0
    seconds = 0.0
    success = True
    if kind in ("press_key", "hotkey"):
        keys = _parse_keys(data, kind)
    elif kind == "type":
        if not text:
            raise ActionParseError('"type" needs non-empty "text"')
        if len(text) > MAX_TEXT:
            raise ActionParseError(f'"text" is longer than {MAX_TEXT} characters; split it up')
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in text):
            raise ActionParseError('"text" must not contain control characters')
    elif kind == "scroll":
        direction = _string(data, "direction").lower()
        if direction not in ("up", "down", "left", "right"):
            raise ActionParseError('"scroll" needs "direction": up, down, left or right')
        raw_amount = _number(data, "amount")
        amount = 5 if raw_amount is None else round(raw_amount)
        if not 1 <= amount <= MAX_SCROLL:
            raise ActionParseError(f'"amount" must be between 1 and {MAX_SCROLL}')
    elif kind == "wait":
        raw_seconds = _number(data, "seconds")
        seconds = 1.0 if raw_seconds is None else raw_seconds
        if not 0 <= seconds <= MAX_WAIT_SECONDS:
            raise ActionParseError(f'"seconds" must be between 0 and {MAX_WAIT_SECONDS}')
    elif kind == "done":
        success = _boolean(data, "success", True)
        text = text.strip() or reason or "Finished."
    elif kind == "ask_user":
        text = text.strip()
        if not text:
            raise ActionParseError('"ask_user" needs "text": the question')

    return Action(
        type=kind, reason=reason, target=target, x=x, y=y, x2=x2, y2=y2, box=box,
        text=text if kind in ("type", "done", "ask_user") else "",
        keys=keys, direction=direction, amount=amount, seconds=seconds,
        success=success, sensitive=sensitive,
    )  # fmt: skip


def _parse_box(
    value: Any, width: int | None, height: int | None
) -> tuple[float, float, float, float] | None:
    """The box only decorates the preview, so a bad one is dropped, not fatal."""
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        left, top, right, bottom = (_number({"box": v}, "box") for v in value)
        result = (
            _axis(left, "box", width), _axis(top, "box", height),
            _axis(right, "box", width), _axis(bottom, "box", height),
        )  # fmt: skip
    except ActionParseError:
        return None
    a, b, c, d = result
    if a is None or b is None or c is None or d is None or a >= c or b >= d:
        return None
    return a, b, c, d


def _parse_keys(data: dict[str, Any], kind: str) -> tuple[str, ...]:
    value = data.get("keys")
    if value is None:
        value = data.get("key")
    if isinstance(value, str):
        # "ctrl+s" is a common shorthand; a lone "+" is the plus key itself.
        value = [value] if len(value) == 1 else [p for p in value.split("+") if p.strip()]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(k, str) and k for k in value)
    ):
        raise ActionParseError(f'"{kind}" needs "keys": a list of key names')
    keys = tuple(normalize_key(k) for k in value)
    if kind == "press_key" and len(keys) != 1:
        raise ActionParseError(
            '"press_key" takes exactly one key; use "hotkey" for combinations'
        )
    if kind == "hotkey":
        if not 2 <= len(keys) <= 4:
            raise ActionParseError('"hotkey" takes 2 to 4 keys, modifiers first')
        if any(k not in MODIFIERS for k in keys[:-1]) or len(set(keys)) != len(keys):
            raise ActionParseError('"hotkey" must be modifiers followed by one key')
    return keys
