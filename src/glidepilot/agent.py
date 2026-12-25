"""The observe, decide, check, act loop."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from glidepilot import prompts
from glidepilot.actions import KEYBOARD_ACTIONS, POINTER_ACTIONS, Action
from glidepilot.audit import AuditLog
from glidepilot.config import Config
from glidepilot.platform.base import Desktop, Frame, PlatformError, WindowInfo, os_name
from glidepilot.platform.desktop import DesktopController
from glidepilot.platform.overlay import Overlay
from glidepilot.providers.base import ProviderError, VisionProvider
from glidepilot.safety import (
    Decision,
    RunStopped,
    SafetyPolicy,
    StepBudgetExceededError,
    StopController,
    TakeoverMonitor,
)

if TYPE_CHECKING:
    from glidepilot.hybrid_operator import SessionMemory
    from glidepilot.tts import Speaker

T = TypeVar("T")

ACT, GUIDE = "act", "guide"
MODES = (ACT, GUIDE)
MAX_DENIALS = 2
MAX_FAILURES = 3
REPEAT_HINT, REPEAT_LIMIT = 2, 6
SAME_POINT = 15  # on the 0..1000 grid
SCREEN_CHANGE_THRESHOLD = 24.0


@dataclass(frozen=True)
class Step:
    """One proposed action, as shown to the user. Secrets are already removed."""

    number: int
    action: dict[str, Any]
    description: str
    reason: str
    categories: tuple[str, ...]
    warning: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "action": self.action,
            "description": self.description,
            "reason": self.reason,
            "categories": list(self.categories),
            "warning": self.warning,
        }


class Channel(Protocol):
    """How a run talks to its user: the terminal or the web remote."""

    def approve(self, step: Step) -> bool: ...
    def ask(self, question: str) -> str: ...
    def guide(self, step: Step) -> None: ...
    def emit(self, event: str, data: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class RunResult:
    status: str  # done, failed, denied, stopped, takeover, budget, stuck or error
    message: str
    steps: int

    @property
    def ok(self) -> bool:
        return self.status == "done"


class _Finish(Exception):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Agent:
    def __init__(
        self,
        desktop: Desktop,
        provider: VisionProvider,
        channel: Channel,
        config: Config,
        stop: StopController,
        audit: AuditLog,
    ) -> None:
        self.desktop = desktop
        self.provider = provider
        self.channel = channel
        self.config = config
        self.stop = stop
        self.audit = audit
        self.policy = SafetyPolicy()
        self._history: list[str] = []
        self._monitor: TakeoverMonitor | None = None
        self._controller: DesktopController | None = None
        self._overlay: Overlay | None = None
        self._step = 0
        self._denials = 0
        self._failures = 0
        self._repeats = 0  # how often the latest step was taken in a row
        self._typed = False  # whether the previous step typed text successfully

    def run(self, task: str, mode: str = ACT) -> RunResult:
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self._log(
            "run_started", task=task, mode=mode, provider=self.provider.name,
            model=self.provider.model, max_steps=self.config.max_steps,
        )  # fmt: skip
        try:
            self._prepare(mode)
            self._loop(task, mode)
            result = RunResult("error", "The run ended unexpectedly.", self._step)
        except _Finish as finish:
            result = RunResult(finish.status, finish.message, self._step)
        except RunStopped as stopped:
            result = RunResult(stopped.status, str(stopped), self._step)
        except (ProviderError, PlatformError) as error:
            result = RunResult("error", str(error), self._step)
        except Exception as error:  # the user must always learn that control has ended
            result = RunResult("error", f"{type(error).__name__}: {error}", self._step)
        finally:
            if self._monitor:
                self._monitor.close()
            if self._overlay:
                self._overlay.hide()
        self._log(
            "run_finished", status=result.status, message=result.message, steps=result.steps
        )
        return result

    # --- setup -----------------------------------------------------------------

    def _prepare(self, mode: str) -> None:
        region = self.desktop.capture.grab().region
        if mode == ACT:
            # Give the user time to let go of the mouse after pressing Start.
            self.stop.sleep(self.config.start_delay)
        elif self.config.overlay:
            self._overlay = Overlay()
        self._monitor = TakeoverMonitor(
            self.stop,
            self.desktop.probe.cursor,
            self.desktop.probe.escape_down,
            region,
            watch_mouse=mode == ACT,
            threshold=self.config.takeover_distance,
        )
        self._monitor.start()
        if mode == ACT:
            # In guide mode this stays None: nothing exists that could touch the desktop.
            self._controller = DesktopController(
                self.desktop.input, self.stop.check, self._monitor, sleep=self.stop.sleep
            )

    # --- main loop ---------------------------------------------------------------

    def _loop(self, task: str, mode: str) -> None:
        previous: Action | None = None
        repeats = 0
        for number in range(1, self.config.max_steps + 1):
            self.stop.check()
            self._step = number
            frame = self.desktop.capture.grab()
            window = self.desktop.windows.foreground()
            self._emit("thinking", step=number)
            action = self._decide(task, mode, frame, window)
            self.stop.check()

            repeats = repeats + 1 if previous and same_step(previous, action) else 1
            previous = action
            if repeats >= REPEAT_LIMIT and action.type not in ("wait", "scroll"):
                raise _Finish(
                    "stuck",
                    f"Stopped after repeating one step: {action.describe()}. The task may already be complete.",
                )

            if repeats > 1 and action.type == "type" and self._typed:
                # Small models like to type the same text again and again.
                self._skip_retyping(action)
                self._repeats = repeats
                continue
            self._typed = False
            self._take(action, frame, mode)
            self._repeats = repeats
        raise StepBudgetExceededError(f"Reached the limit of {self.config.max_steps} steps.")

    def _skip_retyping(self, action: Action) -> None:
        step = self._announce(action, self.policy.evaluate(action, None))
        problem = "This text was already typed in the previous step."
        self._log("step_discarded", step=self._step, reason=problem)
        self._note(
            f"Not executed: {step.description}. {problem} Do the next part of the task, "
            "for example click a button, or finish with done."
        )

    def _decide(self, task: str, mode: str, frame: Frame, window: WindowInfo | None) -> Action:
        size = self.provider.image_size(frame.width, frame.height, self.config.max_image_side)
        pixel_size = size if self.provider.coordinates == "pixel" else None
        system = prompts.system_prompt(os_name(), mode == GUIDE, pixel_size)
        label = " - ".join(filter(None, (window.title, window.app))) if window else ""
        steps_left = self.config.max_steps - self._step + 1
        repeats = self._repeats if self._repeats >= REPEAT_HINT else 0
        prompt = prompts.user_prompt(task, self._history, steps_left, label, repeats)
        image = frame.encode(size)
        return self._abortable(
            lambda: self.provider.next_action(system, prompt, image, sleep=self.stop.sleep)
        )

    def _abortable(self, call: Callable[[], T]) -> T:
        """Run a blocking model call that Stop can abandon at once."""
        finished = threading.Event()
        outcome: list[T | BaseException] = []

        def work() -> None:
            try:
                outcome.append(call())
            except BaseException as error:
                outcome.append(error)
            finally:
                finished.set()

        threading.Thread(target=work, name="glidepilot-model", daemon=True).start()
        self.stop.wait_for(finished)
        value = outcome[0]
        if isinstance(value, BaseException):
            raise value
        return value

    def _take(self, action: Action, frame: Frame, mode: str) -> None:
        if action.type == "done":
            raise _Finish("done" if action.success else "failed", action.text)
        if action.type == "wait":
            self._announce(action, Decision())
            self.stop.sleep(action.seconds)
            self._note(f"Waited {action.seconds:g} seconds.")
            return
        if action.type == "ask_user":
            self._log("question", step=self._step, question=action.text)
            with self._hands_off():
                answer = self.channel.ask(action.text)
            # The answer may be a password, so only its size is recorded.
            self._log("answer", step=self._step, characters=len(answer))
            self._note(f"You asked: {action.text} The owner answered: {answer or '(nothing)'}")
            return

        # Judge the window that has the focus now, not when the screenshot was taken.
        window = self.desktop.windows.foreground()
        decision = self.policy.evaluate(action, window)
        step = self._announce(action, decision)
        if mode == GUIDE:
            self._guide(step, action, frame)
        elif not decision.needs_approval or self._approved(step, action, frame, window):
            self._execute(step, action, frame)

    # --- acting --------------------------------------------------------------------

    def _announce(self, action: Action, decision: Decision) -> Step:
        shown = action
        if decision.redact and action.type == "type":
            mask = f"[{len(action.text)} hidden characters]"
            shown = replace(
                action,
                text=mask,
                reason=action.reason.replace(action.text, mask),
                target=action.target.replace(action.text, mask),
            )
        step = Step(
            number=self._step,
            action=shown.to_dict(),
            description=shown.describe(),
            reason=shown.reason,
            categories=decision.categories,
            warning=" ".join(filter(None, (decision.summary + "." if decision.summary else "",
                                           decision.detail))),
        )  # fmt: skip
        self._log("step", **step.to_dict())
        return step

    def _guide(self, step: Step, action: Action, frame: Frame) -> None:
        if self._overlay:
            self._overlay.show(frame.region, action)
        try:
            self.channel.guide(step)
        finally:
            if self._overlay:
                self._overlay.hide()
        self._log("guided", step=self._step)
        self._note(f"The owner was shown: {step.description}, and says it is done.")

    def _approved(
        self, step: Step, action: Action, frame: Frame | None, window: WindowInfo | None
    ) -> bool:
        self._log("approval_requested", step=self._step, categories=list(step.categories))
        with self._hands_off():
            approved = self.channel.approve(step)
            self.stop.check()
            self._log("approval", step=self._step, approved=approved)
            if not approved:
                self._denials += 1
                if self._denials >= MAX_DENIALS:
                    raise _Finish("denied", "Stopped because you refused two steps.")
                self._note(
                    f"REFUSED by the owner: {step.description}. Do not attempt it again. "
                    "Continue without it, or finish with success false."
                )
                return False
            problem = self._changed_since(action, frame, window)
        if problem:
            self._log("step_discarded", step=self._step, reason=problem)
            self._note(f"Not executed: {step.description}. {problem} Look at the screen again.")
            return False
        return True

    def _changed_since(
        self, action: Action, frame: Frame | None, window: WindowInfo | None
    ) -> str | None:
        """Approval can take minutes. Make sure it still applies to what is on screen."""
        if action.type in ("shell", "python"):
            return None  # no focused window or screen target to restore
        current = self.desktop.windows.foreground()
        focused = (
            window is None or window.same_as(current) or self.desktop.windows.activate(window)
        )
        if action.type in KEYBOARD_ACTIONS and not focused:
            return "Another window has the focus now."
        if (
            frame
            and action.type in POINTER_ACTIONS
            and action.x is not None
            and action.y is not None
        ):
            self.stop.sleep(0.2)
            now = self.desktop.capture.grab()
            before, after = frame.patch(action.x, action.y), now.patch(action.x, action.y)
            if (
                len(before) != len(after)
                or mean_difference(before, after) > SCREEN_CHANGE_THRESHOLD
            ):
                return "The screen changed while waiting for approval."
        return None

    def _execute(self, step: Step, action: Action, frame: Frame) -> None:
        if self._controller is None:
            raise PlatformError("There is no input controller in guide mode.")
        try:
            self._controller.execute(action, frame.region)
        except PlatformError as error:
            self._failures += 1
            self._log("step_failed", step=self._step, error=str(error))
            if self._failures >= MAX_FAILURES:
                raise
            self._note(f"FAILED: {step.description}. {error}")
            return
        self._failures = 0
        self._typed = action.type == "type"
        self._log("executed", step=self._step)
        effect = "Check that it worked."
        if action.type == "click":
            effect = "If that is a text field, it has the focus now and is ready for typing."
        elif action.type == "type":
            effect = "The text is in the field now. Go on with the next part of the task."
        self._note(f"DONE: {step.description}. {effect}")
        self.stop.sleep(self.config.settle_delay)

    # --- helpers -------------------------------------------------------------------

    def _hands_off(self) -> Any:
        return self._monitor.mouse_released() if self._monitor else nullcontext()

    def _note(self, text: str) -> None:
        self._history.append(f"{len(self._history) + 1}. {text}")

    def _emit(self, event: str, **data: Any) -> None:
        self.channel.emit(event, data)

    def _log(self, event: str, **data: Any) -> None:
        self.audit.write(event, data)
        self._emit(event, **data)


def run_hybrid_task(
    task: str,
    desktop: Desktop,
    provider: VisionProvider,
    channel: Channel,
    config: Config,
    stop: StopController,
    audit: AuditLog,
    *,
    mode: str = ACT,
    memory: SessionMemory | None = None,
    speaker: Speaker | None = None,
) -> RunResult:
    """Run one task with commands and scripts as well as the mouse and keyboard.

    Pass the same ``memory`` again to let the next task refer back to this one. Guide mode
    never executes anything, so there it is the same as ``Agent.run``.
    """
    from glidepilot.hybrid_operator import HybridOperator  # it builds on this module

    operator = HybridOperator(
        desktop, provider, channel, config, stop, audit, memory=memory, speaker=speaker
    )
    return operator.run(task, mode)


def same_step(a: Action, b: Action) -> bool:
    """Whether two actions do the same thing. Models rarely repeat exact coordinates."""
    if a.type != b.type:
        return False
    if a.type in POINTER_ACTIONS:
        return all(
            abs((getattr(a, name) or 0) - (getattr(b, name) or 0)) <= SAME_POINT
            for name in ("x", "y", "x2", "y2")
        )
    return (a.text, a.keys, a.direction) == (b.text, b.keys, b.direction)


def mean_difference(a: bytes, b: bytes) -> float:
    """Mean absolute difference per channel, 0 to 255."""
    return sum(abs(p - q) for p, q in zip(a, b, strict=True)) / max(len(a), 1)
