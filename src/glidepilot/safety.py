"""Hard safety guardrails: approval policy, instant stop and user takeover.

There is deliberately no setting that turns approvals off.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from glidepilot.actions import INPUT_ACTIONS, Action
from glidepilot.geometry import ScreenRegion
from glidepilot.platform.base import WindowInfo

# --- stopping -------------------------------------------------------------------


class RunStopped(Exception):
    """The run was aborted. ``status`` is the machine-readable outcome."""

    status = "stopped"


class PanicStopError(RunStopped):
    """Stop button, double Esc or Ctrl+C."""


class UserTakeoverError(RunStopped):
    """The user grabbed the mouse while the agent was in control."""

    status = "takeover"


class StepBudgetExceededError(RunStopped):
    status = "budget"


class StopController:
    """A one-way latch checked between every model call, keystroke and mouse move."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._error: RunStopped | None = None

    def trigger(self, error: RunStopped) -> bool:
        """Stop the run. Only the first cause is kept; returns whether this was it."""
        with self._lock:
            if self._error is not None:
                return False
            self._error = error
            self._event.set()
            return True

    def stop(self, message: str = "Stopped by you.") -> bool:
        return self.trigger(PanicStopError(message))

    @property
    def stopped(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set() and self._error is not None:
            raise self._error

    def sleep(self, seconds: float) -> None:
        """Sleep that ends immediately, by raising, when the run is stopped."""
        self._event.wait(max(seconds, 0))
        self.check()

    def wait_for(self, event: threading.Event, timeout: float | None = None) -> bool:
        """Wait for ``event``; raise if stopped first; ``False`` on timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            self.check()
            if event.wait(0.05):
                self.check()
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False


class TakeoverMonitor:
    """Watches the physical mouse and Esc key while a run is active.

    * Pointer moved ``threshold`` away from where the agent left it: takeover.
    * Pointer pushed into a screen corner by the user: takeover, at any distance.
    * Esc pressed twice within ``double_esc_window`` seconds: panic stop.
    """

    def __init__(
        self,
        stop: StopController,
        cursor: Callable[[], tuple[int, int] | None],
        escape_down: Callable[[], bool],
        region: ScreenRegion,
        *,
        watch_mouse: bool = True,
        threshold: int = 60,
        corner: int = 3,
        double_esc_window: float = 0.6,
        interval: float = 0.015,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._stop = stop
        self._cursor = cursor
        self._escape_down = escape_down
        self._region = region
        self._watch_mouse = watch_mouse
        self._threshold = threshold
        self._corner = corner
        self._window = double_esc_window
        self._interval = interval
        self._clock = clock
        self._lock = threading.RLock()
        self._expected: tuple[int, int] | None = None
        self._hold = 0
        self._esc_was_down = False
        self._last_esc: float | None = None
        self._ignore_esc_until = 0.0
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            self._expected = self._cursor()
        self._thread = threading.Thread(
            target=self._run, name="glidepilot-takeover", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._done.set()
        if self._thread:
            self._thread.join(timeout=1)

    def _run(self) -> None:
        while not self._done.wait(self._interval):
            if self._stop.stopped:
                return
            self.poll()

    @contextmanager
    def mouse_released(self) -> Iterator[None]:
        """Ignore pointer motion: the agent is moving it, or the user was asked to act."""
        with self._lock:
            self._hold += 1
        try:
            yield
        finally:
            with self._lock:
                self._hold -= 1
                self._expected = self._cursor()

    @contextmanager
    def own_escape(self) -> Iterator[None]:
        """The agent itself is pressing Esc; do not count it."""
        with self._lock:
            self._ignore_esc_until = float("inf")
        try:
            yield
        finally:
            with self._lock:
                self._ignore_esc_until = self._clock() + 0.1

    def poll(self) -> None:
        with self._lock:
            self._poll_escape()
            if self._watch_mouse and self._hold == 0:
                self._poll_mouse()

    def _poll_escape(self) -> None:
        now = self._clock()
        down = self._escape_down()
        pressed = down and not self._esc_was_down
        self._esc_was_down = down
        if not pressed or now < self._ignore_esc_until:
            return
        if self._last_esc is not None and now - self._last_esc <= self._window:
            self._stop.trigger(PanicStopError("Stopped: Esc was pressed twice."))
        self._last_esc = now

    def _poll_mouse(self) -> None:
        position = self._cursor()
        if position is None:
            return
        if self._expected is None:
            self._expected = position
            return
        dx, dy = position[0] - self._expected[0], position[1] - self._expected[1]
        if (dx or dy) and self._in_corner(position):
            self._stop.trigger(UserTakeoverError("You moved the mouse into a screen corner."))
        elif dx * dx + dy * dy > self._threshold**2:
            self._stop.trigger(UserTakeoverError("You took over the mouse."))

    def _in_corner(self, position: tuple[int, int]) -> bool:
        r, c = self._region, self._corner
        x, y = position[0] - r.left, position[1] - r.top
        near_x = x <= c or x >= r.width - 1 - c
        near_y = y <= c or y >= r.height - 1 - c
        return near_x and near_y


# --- approval policy --------------------------------------------------------------

MESSAGE = "message"
DELETE = "delete"
PAYMENT = "payment"
CREDENTIALS = "credentials"
COMMAND = "command"
OTHER = "other"

CATEGORY_LABELS = {
    MESSAGE: "Sends or publishes something",
    DELETE: "Deletes or overwrites something",
    PAYMENT: "Involves a payment",
    CREDENTIALS: "Involves a password or sign-in",
    COMMAND: "Runs a command or changes the system",
    OTHER: "The model marked this step as sensitive",
}


def _words(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)")


# Matched against the label of the element being used, after normalization.
_LABELS: dict[str, re.Pattern[str]] = {
    MESSAGE: _words(
        r"send|send now|reply|reply all|forward|post|publish|tweet|submit|share|invite"
        r"|paper ?(?:air)?plane|go live|unsubscribe|rsvp"
    ),
    DELETE: _words(
        r"delete|deletes|deleting|remove|trash|trash ?can|recycle(?: bin)?|bin icon|erase|wipe"
        r"|empty (?:the )?(?:trash|bin|recycle bin)|discard|don'?t save|overwrite|replace"
        r"|factory reset|format(?: disk| drive| volume)|close account|clear (?:all|history|data)"
    ),
    PAYMENT: _words(
        r"pay|pay now|payment|buy|buy now|purchase|check ?out|place (?:your )?order|order now"
        r"|complete order|confirm order|subscribe|upgrade plan|start (?:free )?trial|donate"
        r"|transfer|withdraw|deposit|bid|add to (?:cart|basket|bag)|card number|credit card"
        r"|debit card|cvv|cvc|iban|expiry date|billing"
    ),
    CREDENTIALS: _words(
        r"password|passwords|passcode|passphrase|passkey|pin|pin code|security code|otp"
        r"|one[- ]time (?:code|password)|2fa|verification code|recovery (?:code|key|phrase)"
        r"|seed phrase|secret|secret key|api key|access token|private key|social security(?: number)?"
        r"|ssn|log ?in|sign ?in|sign ?up|authorize"
    ),
    COMMAND: _words(
        r"run|execute|install|uninstall|administrator|as admin|command prompt|command line"
        r"|cmd|powershell|terminal|shell|console|registry editor|regedit|sudo|grant"
        r"|shut ?down|restart|reboot|device manager|disk management|task scheduler"
    ),
}

# "OK" says nothing by itself, so the window title and the model's reason are read too.
_CONFIRM = _words(
    r"ok|okay|yes|confirm|continue|proceed|accept|agree|allow|next|finish|done|apply"
)

_SHELL_TEXT = re.compile(
    r"(?:^|[\s;&|(])(?:"
    r"sudo\s|su\s+-|rm\s+-|rm\s+\S|rmdir\s|del\s+[/\\\w*.\"]|erase\s+\S+\.\w|rd\s+/|format\s+\w:|mkfs|dd\s+if="
    r"|remove-item|invoke-expression|invoke-webrequest|iex\s|set-executionpolicy|start-process"
    r"|reg(?:\.exe)?\s+(?:add|delete|import)|regedit|net\s+(?:user|localgroup|stop|start)\s"
    r"|taskkill|shutdown\s|sc\s+(?:delete|stop|create)|schtasks|diskpart|bcdedit|vssadmin|cipher\s+/w"
    r"|chmod\s|chown\s|kill(?:all)?\s+-|launchctl|osascript|crontab|systemctl|apt(?:-get)?\s|brew\s"
    r"|pip3?\s+install|npm\s+(?:i|install|run)\s|git\s+(?:push|reset|clean)"
    r"|(?:curl|wget)\s+\S+.*\|\s*(?:ba|z)?sh"
    r"|(?:cmd|powershell|pwsh|bash|zsh|sh|wscript|cscript|mshta|rundll32)(?:\.exe)?\s+[-/]"
    r")"
)
_SHELL_LAUNCH = re.compile(
    r"^\W*(?:cmd|command prompt|powershell|windows powershell|pwsh|wt|windows terminal|terminal|iterm2?"
    r"|bash|konsole|xterm|gnome-terminal|regedit|registry editor|diskpart)(?:\.exe)?\W*$"
)

_TERMINAL_APPS = frozenset(
    {
        "cmd", "powershell", "pwsh", "windowsterminal", "wt", "conhost", "openconsole", "wsl",
        "mintty", "putty", "alacritty", "wezterm-gui", "wezterm", "kitty", "terminal", "iterm2",
        "iterm", "warp", "ghostty", "hyper", "konsole", "gnome-terminal", "gnome-terminal-server",
        "xterm", "uxterm", "xfce4-terminal", "tilix", "terminator", "urxvt", "st", "kgx",
        "ptyxis", "foot", "regedit",
    }
)  # fmt: skip
_TERMINAL_TITLE = _words(
    r"command prompt|windows powershell|powershell|windows terminal|terminal|registry editor"
)
_MESSAGING = _words(
    r"slack|discord|telegram|telegramdesktop|whatsapp|signal|teams|ms-teams|microsoft teams|messenger"
    r"|messages|skype|zoom chat|wechat|weixin|mattermost|element|gmail|outlook|thunderbird|mail"
)
_MESSAGE_FIELD = _words(
    r"message|messages|chat|reply|compose|composer|comment|tweet|post|caption|dm|direct message|status"
)
_RUN_DIALOG = _words(r"run dialog|run box|run window|run command")
_NAVIGATION_KEYS = frozenset(
    {"esc", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}
)

_SENSITIVE_HOTKEYS: dict[frozenset[str], str] = {
    frozenset({"ctrl", "enter"}): MESSAGE,
    frozenset({"cmd", "enter"}): MESSAGE,
    frozenset({"alt", "s"}): MESSAGE,
    frozenset({"cmd", "shift", "d"}): MESSAGE,
    frozenset({"shift", "delete"}): DELETE,
    frozenset({"cmd", "backspace"}): DELETE,
    frozenset({"cmd", "delete"}): DELETE,
    frozenset({"ctrl", "delete"}): DELETE,
    frozenset({"ctrl", "shift", "delete"}): DELETE,
    frozenset({"cmd", "shift", "backspace"}): DELETE,
    frozenset({"win", "r"}): COMMAND,
    frozenset({"win", "x"}): COMMAND,
    frozenset({"ctrl", "alt", "t"}): COMMAND,
    frozenset({"ctrl", "shift", "enter"}): COMMAND,
    frozenset({"alt", "f2"}): COMMAND,
}


def normalize_label(text: str) -> str:
    """Fold case, compatibility characters and invisible characters before matching."""
    folded = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'")
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return " ".join(visible.replace("_", " ").split())


def looks_like_card_number(text: str) -> bool:
    for match in re.finditer(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)", text):
        digits = [int(c) for c in match.group() if c.isdigit()]
        total = sum(digits[-1::-2]) + sum(sum(divmod(d * 2, 10)) for d in digits[-2::-2])
        if total % 10 == 0:
            return True
    return False


@dataclass(frozen=True)
class Decision:
    categories: tuple[str, ...] = ()
    detail: str = ""

    @property
    def needs_approval(self) -> bool:
        return bool(self.categories)

    @property
    def redact(self) -> bool:
        """Typed text must not reach the audit log or the timeline."""
        return CREDENTIALS in self.categories or PAYMENT in self.categories

    @property
    def summary(self) -> str:
        return "; ".join(CATEGORY_LABELS[c] for c in self.categories)


class SafetyPolicy:
    """Decides which actions need an explicit yes from the user.

    Works on evidence it can check itself (the action, the keys, the typed text and the
    focused window reported by the OS) plus the model's description of the target. When
    the focused window is unknown, submitting input counts as sensitive.
    """

    def evaluate(self, action: Action, window: WindowInfo | None) -> Decision:
        if action.type not in INPUT_ACTIONS or action.type in ("move", "scroll"):
            # Moving and scrolling change nothing. Honour the model's own flag anyway.
            flagged = action.type in INPUT_ACTIONS and action.sensitive
            return Decision((OTHER,)) if flagged else Decision()

        found: list[str] = []
        notes: list[str] = []

        def flag(category: str, note: str = "") -> None:
            if category not in found:
                found.append(category)
            if note and note not in notes:
                notes.append(note)

        target = normalize_label(action.target)
        title = normalize_label(window.title) if window else ""
        app = normalize_label(window.app).removesuffix(".exe") if window else ""
        app_words = f"{title} {app}"
        terminal = app.replace(" ", "-") in _TERMINAL_APPS or bool(
            _TERMINAL_TITLE.search(title) and not _is_browser(app)
        )
        run_dialog = title == "run" or bool(_RUN_DIALOG.search(target))
        submits = action.type == "press_key" and action.keys[0] in ("enter", "space")
        typed_enter = action.type == "type" and "\n" in action.text

        for category, pattern in _LABELS.items():
            if action.type == "type" and category in (MESSAGE, COMMAND):
                continue  # typing in a "Send to" or "Run" field is judged below
            if pattern.search(target):
                flag(category)

        if submits or _CONFIRM.search(target):
            context = f"{title} | {normalize_label(action.reason)}"
            for category, pattern in _LABELS.items():
                if pattern.search(context):
                    flag(category)
            if "user account control" in title:
                flag(COMMAND)

        if (submits and action.keys[0] == "enter") or typed_enter:
            if window is None:
                flag(OTHER, "GlidePilot cannot tell which window would receive Enter.")
            elif _MESSAGING.search(app_words) or _MESSAGE_FIELD.search(target):
                flag(MESSAGE, "Enter may send this message.")

        if terminal or run_dialog:
            harmless = action.type in ("click", "double_click") or (
                action.type == "press_key" and action.keys[0] in _NAVIGATION_KEYS
            )
            if not harmless:
                flag(COMMAND, "The focused window can run commands.")

        if action.type == "type":
            text = normalize_label(action.text)
            if _SHELL_TEXT.search(text) or _SHELL_LAUNCH.search(text):
                flag(COMMAND, "The text looks like a shell command.")
            if looks_like_card_number(action.text):
                flag(PAYMENT, "The text looks like a card number.")

        if action.type == "press_key" and action.keys[0] == "delete":
            flag(DELETE, "Delete can remove files or messages.")
        if action.type == "hotkey":
            combo = frozenset(action.keys)
            if combo in _SENSITIVE_HOTKEYS:
                flag(_SENSITIVE_HOTKEYS[combo])
            if app == "explorer" and combo == {"ctrl", "d"}:
                flag(DELETE)

        if action.sensitive and not found:
            flag(OTHER)
        return Decision(tuple(found), " ".join(notes))


def _is_browser(app: str) -> bool:
    return app in {
        "chrome", "google chrome", "google-chrome", "msedge", "microsoft edge", "firefox",
        "safari", "brave", "brave browser", "opera", "vivaldi", "arc", "chromium",
    }  # fmt: skip
