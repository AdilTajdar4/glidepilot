"""The terminal as a run's channel to the user."""

from __future__ import annotations

import queue
import sys
import threading
from typing import Any

from glidepilot.agent import Step
from glidepilot.safety import PanicStopError, StopController


class LineReader:
    """Reads stdin on a thread, so a stop can interrupt a prompt that is waiting."""

    def __init__(self) -> None:
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _read(self) -> None:
        for line in sys.stdin:
            self._lines.put(line.rstrip("\r\n"))
        self._lines.put(None)

    def read(self, stop: StopController, timeout: float | None = None) -> str | None:
        """The next line, or ``None`` at end of input or on timeout."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._read, daemon=True)
            self._thread.start()
        while not self._lines.empty():
            self._lines.get_nowait()  # keys pressed before the question are not an answer
        waited = 0.0
        while timeout is None or waited < timeout:
            stop.check()
            try:
                return self._lines.get(timeout=0.1)
            except queue.Empty:
                waited += 0.1
        return None


class ConsoleChannel:
    def __init__(
        self, stop: StopController, approval_timeout: float, reader: LineReader
    ) -> None:
        self._stop = stop
        self._timeout = approval_timeout
        self._reader = reader
        self._interactive = sys.stdin is not None and sys.stdin.isatty()

    def approve(self, step: Step) -> bool:
        print(f"\n  Approval needed: {step.description}")
        print(f"  {step.warning}")
        if not self._interactive:
            print("  Refused: there is no terminal to ask for approval.")
            return False
        print(
            "  Allow this step? Type yes to approve, anything else to refuse: ",
            end="",
            flush=True,
        )
        answer = self._reader.read(self._stop, self._timeout)
        if answer is None:
            print("\n  Refused: no answer.")
        return (answer or "").strip().lower() in ("y", "yes")

    def ask(self, question: str) -> str:
        print(f"\n  GlidePilot asks: {question}")
        if not self._interactive:
            raise PanicStopError(
                "Stopped: the agent asked a question but there is no terminal."
            )
        print("  Your answer: ", end="", flush=True)
        return (self._reader.read(self._stop) or "").strip()

    def guide(self, step: Step) -> None:
        if not self._interactive:
            raise PanicStopError("Guide mode in the terminal needs an interactive terminal.")
        print("  Do this step yourself, then press Enter here. ", end="", flush=True)
        if self._reader.read(self._stop) is None:
            raise PanicStopError("Stopped: the terminal was closed.")

    def emit(self, event: str, data: dict[str, Any]) -> None:
        if event == "step":
            print(f"{data['number']:>3}. {data['description']}")
            if data["reason"]:
                print(f"     {data['reason']}")
            action = data["action"]
            if "x" in action:
                print(f"     at {action['x']:g}, {action['y']:g} on a 0-1000 grid")
        elif event == "step_failed":
            print(f"     Failed: {data['error']}")
        elif event == "step_discarded":
            print(f"     Skipped: {data['reason']}")
        sys.stdout.flush()
