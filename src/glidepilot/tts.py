"""Short spoken feedback that never blocks, never lags behind and never raises."""

from __future__ import annotations

import base64
import importlib.util
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any

from glidepilot.platform.win32 import powershell_path

MAX_SPOKEN = 240
MAX_SECONDS = 30.0

# The text arrives on stdin, so it can never be read as PowerShell code.
_SAPI = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
Add-Type -AssemblyName System.Speech
$language = [Console]::In.ReadLine()
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::In.ReadLine()))
$speaker = [System.Speech.Synthesis.SpeechSynthesizer]::new()
if ($language) {
    $voice = $speaker.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $language
    } | Select-Object -First 1
    if ($voice) { $speaker.SelectVoice($voice.VoiceInfo.Name) }
}
$speaker.Rate = 1
$speaker.Speak($text)
"""
_PYTTSX3 = """
import base64, sys
import pyttsx3
sys.stdin.readline()
engine = pyttsx3.init()
engine.say(base64.b64decode(sys.stdin.readline()).decode("utf-8"))
engine.runAndWait()
"""

# Starts speaking one text and returns the process to wait for or kill.
Backend = Callable[[str], Any]


def tts_enabled(default: bool = True) -> bool:
    """``GLIDEPILOT_TTS`` decides; without it, ``default`` does."""
    value = os.environ.get("GLIDEPILOT_TTS", "").strip().lower()
    return value not in ("0", "false", "no", "off") if value else default


def script_language(text: str) -> str:
    """The language a voice must know to read this script, or "" for Latin letters.

    Roman Urdu is written in Latin letters, which every installed voice can read.
    """
    if any(char in "ٹڈڑںےھہگچپژ" for char in text):
        return "ur"
    if any("\u0600" <= char <= "\u06ff" for char in text):
        return "ar"
    return "hi" if any("\u0900" <= char <= "\u097f" for char in text) else ""


def _start(arguments: list[str], data: str) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        arguments,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        encoding="utf-8",
    )
    assert process.stdin is not None
    try:
        with process.stdin as pipe:
            pipe.write(data)
    except OSError:  # it ended before reading; waiting for it tells the rest
        pass
    return process


def _encoded(text: str) -> str:
    return f"{script_language(text)}\n{base64.b64encode(text.encode()).decode('ascii')}\n"


def find_backend() -> Backend | None:
    """The speech engine of this computer, or ``None`` where there is none."""
    if sys.platform == "win32":
        shell = powershell_path()
        if os.path.exists(shell):
            arguments = [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SAPI]
            return lambda text: _start(arguments, _encoded(text))
        if importlib.util.find_spec("pyttsx3") is not None:
            return lambda text: _start([sys.executable, "-c", _PYTTSX3], _encoded(text))
    elif sys.platform == "darwin":
        say = shutil.which("say")
        if say:
            return lambda text: _start([say, "-f", "-"], text)
    return None


class Speaker:
    """Speaks only the newest text: a new one replaces whatever is waiting or playing."""

    def __init__(self, enabled: bool = True, backend: Backend | None = None) -> None:
        self._enabled = tts_enabled(enabled)
        self._backend = backend or find_backend()
        self._changed = threading.Condition()
        self._next: str | None = None
        self._generation = 0  # grows whenever the current speech becomes stale
        self._busy = False
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def available(self) -> bool:
        return self._backend is not None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value
        if not value:
            self.stop()

    def speak(self, text: str) -> bool:
        """Queue ``text`` and return at once. ``False`` means that it will stay silent."""
        text = " ".join(str(text or "").split())
        if len(text) > MAX_SPOKEN:
            text = text[:MAX_SPOKEN].rsplit(" ", 1)[0] + "…"
        with self._changed:
            if not text or not self._enabled or self._closed or self._backend is None:
                return False
            self._next = text
            self._generation += 1
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._work, name="glidepilot-tts", daemon=True
                )
                try:
                    self._thread.start()
                except RuntimeError:  # the system is out of threads
                    self._thread = self._next = None
                    return False
            self._changed.notify_all()
            return True

    def stop(self) -> None:
        """Fall silent now and forget what was waiting."""
        with self._changed:
            self._next = None
            self._generation += 1
            self._changed.notify_all()

    def close(self) -> None:
        self.stop()
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            thread = self._thread
        if thread:
            thread.join(1)

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until everything has been said."""
        with self._changed:
            return self._changed.wait_for(
                lambda: self._next is None and not self._busy, timeout
            )

    def _work(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._next is not None or self._closed)
                if self._closed:
                    return
                text, self._next = self._next, None
                generation, self._busy = self._generation, True
            try:
                self._say(text or "", generation)
            except Exception:  # feedback is optional; a broken engine must not matter
                self._backend = None
            finally:
                with self._changed:
                    self._busy = False
                    self._changed.notify_all()

    def _say(self, text: str, generation: int) -> None:
        backend = self._backend
        process = backend(text) if backend else None
        if process is None:
            return
        try:
            waited = 0.0
            while process.poll() is None and waited < MAX_SECONDS:
                with self._changed:
                    if self._changed.wait_for(lambda: self._generation != generation, 0.05):
                        return
                waited += 0.05
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
