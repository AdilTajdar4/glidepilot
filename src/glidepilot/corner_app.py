"""Floating desktop channel. Only the UI thread touches Tk."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from functools import partial
from types import SimpleNamespace
from typing import Any

from glidepilot import config, fast_router, voice
from glidepilot.agent import ACT, GUIDE, Agent
from glidepilot.hybrid_operator import HybridOperator, SessionMemory
from glidepilot.platform.base import PlatformError
from glidepilot.platform.desktop import open_desktop
from glidepilot.platform.win32 import powershell_path
from glidepilot.platform.window import wait_until
from glidepilot.providers import PRESETS, create_provider, find_key
from glidepilot.server import ApiError, RunManager
from glidepilot.tts import Speaker

PROVIDERS = {
    "Gemini · Free tier": "gemini",
    "OpenAI": "openai",
    "Claude": "anthropic",
    "Groq · Free tier": "groq",
    "DeepSeek · Paid, text only": "deepseek",
    "OpenRouter · Free vision": "openrouter",
    "Ollama · Free local": "ollama",
}
BG, PANEL, WHITE, MINT, RED = "#111622", "#252e40", "#f3f6ff", "#60efd1", "#f63250"
EDGE, MUTED, TEAL, AMBER = "#2c3850", "#9fb0d0", "#2a9c8a", "#ffc861"

# Sizes at 96 dpi. Idle, the widget is only the orb; active, one slim row.
ORB_SIZE = 48
PILL_WIDTH, PILL_HEIGHT = 400, 48
POPOVER_GAP = 8
HOVER_SECONDS = 0.35  # rest the pointer on the orb this long to open the pill
IDLE_SECONDS = 8.0  # an unused pill closes after this
LONG_RESULT = 80  # longer results open in a card, because the pill has two short lines
PLACEHOLDER = "Ask or say anything" + ("  ·  Ctrl+Alt+M" if sys.platform == "win32" else "")

SPEECH = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new()
$engine.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
$engine.InitialSilenceTimeout = [TimeSpan]::FromSeconds(6)
while ($null -ne [Console]::ReadLine()) {
    try {
        $engine.SetInputToDefaultAudioDevice()
        [Console]::WriteLine('ready')
        $result = $engine.Recognize()
        $engine.SetInputToNull()
        [Console]::WriteLine('text:' + $result.Text)
    } catch {
        [Console]::WriteLine('error')
        break
    }
}
$engine.Dispose()
"""


class Speech:
    def __init__(self):
        self.process = None
        self.events: queue.SimpleQueue[tuple[object, str]] = queue.SimpleQueue()

    def _whisper(self, cancel, language):
        def emit(message):
            self.events.put((cancel, message))

        try:
            voice.listen_once(language, cancel, emit)
        except Exception as error:
            emit("error:" + str(error))

    def listen(self, language="auto"):
        if language not in voice.LANGUAGES.values():
            raise ValueError("Choose a speech language")
        if importlib.util.find_spec("faster_whisper") is not None:
            self.process = threading.Event()
            threading.Thread(
                target=self._whisper, args=(self.process, language), daemon=True
            ).start()
            return
        if sys.platform != "win32":
            raise RuntimeError('Voice needs: pip install "glidepilot[voice]"')
        if getattr(self, "language", None) != language:
            self.close()
            self.language = language
        if self.process is None or self.process.poll() is not None:
            self.process = subprocess.Popen(
                [
                    powershell_path(),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    SPEECH
                    if language == "auto"
                    else SPEECH.replace(
                        "SpeechRecognitionEngine]::new()",
                        f"SpeechRecognitionEngine]::new([Globalization.CultureInfo]::new('{language}'))",
                    ),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                encoding="utf-8",
                errors="replace",
            )
        threading.Thread(target=self._capture, args=(self.process,), daemon=True).start()

    def _capture(self, process):
        try:
            process.stdin.write("listen\n")
            process.stdin.flush()
            if process.stdout.readline().strip() == "ready":
                self.events.put((process, "ready"))
                line = process.stdout.readline().strip()
                if line.startswith("text:"):
                    self.events.put((process, line))
                    return
        except OSError:
            pass
        self.events.put((process, "error"))

    def close(self):
        process, self.process = self.process, None
        if isinstance(process, threading.Event):
            process.set()
        elif process and process.poll() is None:
            process.kill()


def parse_voice(text: str) -> str:
    text = " ".join(text.split())
    return "" if fast_router.is_cancel(text) else text


def saved_language():
    language = os.getenv("GLIDEPILOT_LANGUAGE") or config.read_file().get("language")
    return language if language in voice.LANGUAGES.values() else "auto"


def preferences():
    if "provider" not in config.read_file() and not os.getenv("GLIDEPILOT_PROVIDER"):
        return config.load({"provider": "gemini"})
    return config.load()


def save_provider(name, model, key):
    preset = PRESETS[name]
    keys = dict(config.read_file().get("api_keys", {}))
    if key.strip():
        keys[name] = key.strip()
    if preset.key_required and not find_key(preset, config.Config(api_keys=keys))[0]:
        raise config.ConfigError("Enter an API key first")
    config.save(dict(provider=name, model=model.strip(), api_keys=keys, base_url=""))


class Controller:
    def __init__(self):
        self.mode = ACT
        self.memory = SessionMemory()
        self.speaker = Speaker(config.read_file().get("tts", True) is not False)
        self.run = None
        self.speech = Speech()
        self.language = saved_language()
        self.local: queue.SimpleQueue[
            tuple[threading.Event, str, str | None, fast_router.Command | None, bool]
        ] = queue.SimpleQueue()
        self.launch = None
        self.listening = False
        self.status = PLACEHOLDER
        self.pending: dict[str, Any] | None = None

    @property
    def busy(self):
        return (
            self.listening
            or self.run is not None
            or self.launch is not None
            or bool(self.pending and self.pending["kind"] == "plan")
        )

    def toggle(self):
        if not self.busy:
            self.mode = ACT if self.mode == GUIDE else GUIDE

    def mic(self):
        if not self.busy:
            self.speaker.stop()  # or the microphone would hear it
            self.speech.listen(self.language)
            self.listening = True
            self.status = "Starting microphone…"

    def _plan(self, provider, task, cancel):
        try:
            plan = provider.plan(task).strip()
            if not plan:
                raise RuntimeError("The model sent an empty plan. Try again")
            self.local.put((cancel, "Plan ready", plan, None, True))
        except Exception as error:
            self.local.put((cancel, str(error), None, None, False))

    def _open(self, command, cancel):
        try:
            result = fast_router.execute(command, cancel)
        except Exception as error:
            self.local.put((cancel, str(error), None, command, False))
        else:
            self.local.put((cancel, result, None, command, True))

    def submit(self, task):
        if self.busy or not task.strip():
            return
        self.pending = None  # a result card from the previous task
        command = fast_router.route(task)
        if command and self._local(task, command):
            return
        settings = preferences()
        if "start_delay" not in config.read_file() and not os.getenv("GLIDEPILOT_START_DELAY"):
            settings.start_delay = 0
        preset = PRESETS.get(settings.provider)
        if preset and preset.key_required and not find_key(preset, settings)[0]:
            raise config.ConfigError("Open Settings to add your " + preset.name + " key")
        provider = create_provider(settings)
        if settings.provider == "deepseek" and self.mode == GUIDE:
            # It cannot see the screen to point at things, so it writes the steps down.
            self.status = "Planning…"
            self.launch = threading.Event()
            threading.Thread(
                target=self._plan, args=(provider, task, self.launch), daemon=True
            ).start()
            return
        operator: Callable[..., Agent] = Agent
        if self.mode == ACT:
            operator = partial(HybridOperator, memory=self.memory, speaker=self.speaker)
        manager = RunManager(
            open_desktop(settings.monitor, settings.input_backend), provider, settings, operator
        )
        manager.start(task, self.mode)
        self.run = manager
        self.status = "Starting…"

    def _local(self, task, command):
        """Run a fixed command at once. ``False`` leaves the task to the operator."""
        windows = sys.platform == "win32"
        if command.kind in {"open", "search", "play", "videos"}:
            if (
                command.kind == "open"
                and not windows
                and not command.value.startswith("https:")
            ):
                return False  # the fixed app names are Windows programs
            self.launch = threading.Event()
            self.status = "Opening · " + command.label
            self.speaker.speak("Opening " + command.label)
            threading.Thread(
                target=self._open, args=(command, self.launch), daemon=True
            ).start()
        else:
            try:
                self.status = fast_router.execute(command)
            except PlatformError:
                if windows:
                    raise
                return False
        # Typed text may be private, so only the kind of action is remembered.
        self.memory.begin("type some text" if command.kind == "type" else task)
        if self.launch is None:
            self.memory.record_action(command.label)
            self.memory.finish("done", command.label)
        return True

    def set_tts(self, enabled):
        self.speaker.enabled = enabled
        config.save({"tts": enabled})
        self.status = "Voice feedback · " + ("on" if enabled else "off")

    def close(self):
        self.stop()
        self.speech.close()
        self.speaker.close()
        if self.run:
            self.run.join(1)

    def stop(self):
        self.speaker.stop()
        if self.pending and self.pending["kind"] in {"plan", "note"}:
            self.pending = None
        if self.launch:
            self.launch.set()
            self.launch = None
        if self.listening:
            self.speech.close()
            self.listening = False
        if self.run:
            self.run.stop("Stopped from widget")
        self.status = "Stopping…" if self.run else "Stopped"

    def answer(self, prompt, value):
        if self.run and prompt == self.pending:
            self.run.resolve(prompt["id"], prompt["kind"], value)
            self.pending = None

    def poll(self):
        while not self.local.empty():
            token, result, plan, command, ok = self.local.get()
            if token is self.launch:
                self.status = result
                if command:
                    self.memory.record_action(command.label, ok)
                    if ok and command.kind == "open":
                        self.memory.record_app(command.label)
                    self.memory.finish("done" if ok else "failed", command.label)
                if plan:
                    self.pending = {"kind": "plan", "question": plan}
                self.launch = None
        while not self.speech.events.empty():
            process, event = self.speech.events.get()
            if process is not self.speech.process or not self.listening:
                continue
            if event == "decoding":
                self.status = "Recognizing… First use downloads Whisper"
                continue
            if event == "ready":
                self.status = "Listening…"
                continue
            self.listening = False
            if event.startswith("error"):
                self.speech.close()
                self.status = event[6:] or "Check mic access and Windows speech language"
            else:
                task = parse_voice(event[5:])
                self.status = "Cancelled" if event[5:] else "No speech detected"
                try:
                    self.submit(task)
                except (OSError, ValueError, RuntimeError, ApiError) as error:
                    # Spoken words are not in the text box, so show what was understood.
                    raise RuntimeError(f"{error} · Heard: {task}") from error
        if self.run:
            state = self.run.snapshot()
            self.pending = state["pending"]
            self.status = state["phase"].capitalize() + "…"
            if not state["running"]:
                result = state["result"]
                self.status = result["status"].capitalize() + " · " + result["message"]
                if len(result["message"]) > LONG_RESULT:
                    self.pending = {"kind": "note", "question": result["message"]}
                self.run = None
            elif self.pending:
                self.status = "Waiting for you"
            elif state["phase"] == "acting" and state["steps"]:
                step = state["steps"][-1]
                self.status = step.get("reason") or step["description"]


class Windows:
    """Keep the Tk wrapper passive except during explicit keyboard editing."""

    def __init__(self, root):
        self.user = ctypes.windll.user32  # type: ignore[attr-defined]
        self.user.GetAncestor.restype = self.user.GetForegroundWindow.restype = wintypes.HWND
        self.previous = self.user.GetForegroundWindow()
        root.deiconify()
        root.update_idletasks()
        self.hwnd = wintypes.HWND(self.user.GetAncestor(wintypes.HWND(root.winfo_id()), 2))
        style = self.user.GetWindowLongW(self.hwnd, -20)
        self.user.SetWindowLongW(self.hwnd, -20, style | 0x08000080)  # NOACTIVATE | TOOLWINDOW
        self.release()
        self.user.SetWindowDisplayAffinity(self.hwnd, 0x11)  # exclude provider screenshots
        rect = wintypes.RECT()
        self.user.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        self.right, self.bottom = rect.right, rect.bottom

    def edit(self, event):
        if str(event.widget["state"]) == "disabled":
            return "break"
        current = self.user.GetForegroundWindow()
        if current != self.hwnd.value:
            self.previous = current
            self.user.SetForegroundWindow(self.hwnd)
        event.widget.focus_set()

    def release(self):
        if self.user.GetForegroundWindow() == self.hwnd.value and self.previous:
            previous = self.previous
            self.user.SetForegroundWindow(wintypes.HWND(previous))
            # Keys sent before the switch completes would land in the widget.
            wait_until(lambda: self.user.GetForegroundWindow() == previous, 0.3)
        self.previous = None

    def hotkey(self):
        # Read M every time: its low bit reports a tap that fell between two polls.
        tapped = self.user.GetAsyncKeyState(77) & 0x8001
        return bool(
            tapped and all(self.user.GetAsyncKeyState(code) & 0x8000 for code in (17, 18))
        )

    def shape(self, boxes):
        """Clip the window to rounded boxes: (left, top, right, bottom, corner diameter)."""
        gdi = ctypes.windll.gdi32  # type: ignore[attr-defined]
        gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
        combined = None
        try:
            for a, b, c, d, r in boxes:
                region = wintypes.HANDLE(gdi.CreateRoundRectRgn(a, b, c + 1, d + 1, r, r))
                if not region:
                    return
                if combined is None:
                    combined = region
                else:
                    ok = gdi.CombineRgn(combined, combined, region, 2)  # RGN_OR
                    gdi.DeleteObject(region)
                    if not ok:
                        return
            if combined and self.user.SetWindowRgn(self.hwnd, combined, True):
                combined = None  # Windows owns the region after success
        finally:
            if combined:
                gdi.DeleteObject(combined)


def blend(a, b, amount):
    """The color between two #rrggbb colors."""
    pairs = ((int(a[i : i + 2], 16), int(b[i : i + 2], 16)) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in pairs)


class Widget:
    """An orb that opens into a one-row pill. Everything else lives in a popover above it."""

    def __init__(self, root):
        import tkinter as tk

        self.tk = tk
        self.root = root
        self.c = Controller()
        self.collapsed = True
        self.settings = self.down = self.editing = self.inside = False
        self.prompt = None
        self.hover = None  # since when the pointer rests on the orb
        self.used = time.monotonic()
        self.opened = 0.0
        self.animating = False
        self.dragging = False
        self.seen = self.c.status
        # Fonts follow the display scaling by themselves; drawings in pixels do not.
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        root.withdraw()
        root.title("GlidePilot")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.0)
        root.configure(bg=BG)
        root.option_add("*Font", "{Segoe UI} 10")
        root.update_idletasks()
        self.win = Windows(root) if sys.platform == "win32" else None
        if not self.win:
            root.deiconify()
        self.right = (self.win.right if self.win else root.winfo_screenwidth()) - 18
        self.bottom = (self.win.bottom if self.win else root.winfo_screenheight()) - 18

        self.orb = self.mark(root)
        self.drag(self.orb, self.expand)
        self.orb.bind("<Enter>", lambda e: self.rest(True))
        self.orb.bind("<Leave>", lambda e: self.rest(False))

        self.pill = tk.Canvas(
            root, width=PILL_WIDTH, height=PILL_HEIGHT, bg=BG, highlightthickness=0
        )
        for color, inset in ((EDGE, 0), (BG, 1)):
            middle = PILL_HEIGHT / 2
            self.pill.create_line(
                middle, middle, PILL_WIDTH - middle, middle,
                width=PILL_HEIGHT - 2 * inset, fill=color, capstyle="round",
            )  # fmt: skip
        self.enlarge(self.pill)
        self.mic_orb = self.mark(self.pill)
        self.mic_orb.place(x=0, y=0)
        self.drag(self.mic_orb, self.mic)
        self.mic_orb.bind("<Button-3>", lambda e: self.collapse())
        row = tk.Frame(self.pill, bg=BG)
        row.place(
            x=self.px(ORB_SIZE + 4),
            y=self.px(5),
            width=self.px(PILL_WIDTH - ORB_SIZE - 18),
            height=self.px(PILL_HEIGHT - 10),
        )
        self.stop: Any = None
        self.gear = self.cog(row)
        self.gear.pack(side="right")
        self.mode = self.chip(row, "Act", TEAL, self.toggle_mode)
        self.stop = self.chip(row, "■ Stop", RED, self.c.stop)
        self.busy_shown = None
        center = tk.Frame(row, bg=BG)
        center.pack(side="left", fill="both", expand=True, padx=(0, 6))
        self.ticker = tk.Label(
            center, bg=BG, fg=MUTED, anchor="w", justify="left", cursor="xterm",
            font=("Segoe UI", 9), wraplength=self.px(PILL_WIDTH - ORB_SIZE - 124),
        )  # fmt: skip
        self.ticker.place(relwidth=1, relheight=1)
        self.drag(self.ticker, self.edit)
        self.entry = self.input(center)
        self.entry.configure(bg=BG)
        self.entry.bind("<Return>", lambda e: self.safe(self.send))
        self.entry.bind("<FocusOut>", lambda e: self.leave_entry())

        self.panel = tk.Frame(root, bg=BG, padx=16, pady=10)
        self.gap = tk.Frame(root, bg=BG, height=self.px(POPOVER_GAP))
        root.bind("<Escape>", lambda e: self.escape())
        root.bind("<Enter>", lambda e: self.point(True))
        root.bind("<Leave>", lambda e: self.point(False))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.show_mode()
        self.arrange()
        root.attributes("-alpha", 0.97)
        self.tick()

    # --- drawing -------------------------------------------------------------------------

    def px(self, value):
        return round(value * self.scale)

    def mark(self, parent):
        """The orb: a dark glass disc, a ring for the pulse and a two-facet glider."""
        canvas = self.tk.Canvas(
            parent, width=ORB_SIZE, height=ORB_SIZE, bg=BG, highlightthickness=0, cursor="hand2"
        )
        canvas.create_oval(2, 2, 46, 46, fill="#182032", outline=EDGE, width=1)
        canvas.create_oval(4, 4, 44, 44, outline="", width=2, tags="pulse")
        canvas.create_polygon(12, 25, 36, 13, 22, 28, fill=MINT, outline="")
        canvas.create_polygon(36, 13, 26, 35, 22, 28, fill=TEAL, outline="")
        self.enlarge(canvas)
        return canvas

    def enlarge(self, canvas):
        if self.scale == 1:
            return
        canvas.scale("all", 0, 0, self.scale, self.scale)
        for item in canvas.find_all():
            width = float(canvas.itemcget(item, "width"))
            canvas.itemconfigure(item, width=width * self.scale)
        for side in ("width", "height"):
            canvas.configure({side: round(float(canvas[side]) * self.scale)})

    def pulse(self, now):
        """A soft ring that breathes while listening, working or waiting for an answer."""
        canvas = self.orb if self.collapsed else self.mic_orb
        if not self.c.busy:
            return canvas.itemconfigure("pulse", outline="")
        beat = now % 1.4 / 1.4
        color = AMBER if self.prompt else MINT if self.c.listening else "#6fa8ff"
        inset = (7 - 5 * beat) * self.scale
        size = ORB_SIZE * self.scale
        canvas.coords("pulse", inset, inset, size - inset, size - inset)
        canvas.itemconfigure("pulse", outline=blend(color, "#182032", beat))

    def chip(self, parent, text, color, command):
        """A flat label that works as a button and never takes the focus."""
        chip = self.tk.Label(
            parent,
            text=text,
            bg=color,
            fg=WHITE,
            font=("Segoe UI", 9, "bold"),
            padx=7,
            pady=2,
            cursor="hand2",
        )

        self.press(chip, command)
        return chip

    def press(self, widget, command):
        def run(event):
            # The pill opens under the pointer, so a second click could land here by accident.
            if widget is self.stop or time.monotonic() - self.opened > 0.4:
                self.safe(command)

        widget.bind("<ButtonRelease-1>", run)

    def cog(self, parent):
        """The settings button, drawn because not every font has a gear."""
        canvas = self.tk.Canvas(
            parent, width=26, height=26, bg=BG, highlightthickness=0, cursor="hand2"
        )
        for x, y in ((8, 0), (5.7, 5.7), (0, 8), (-5.7, 5.7)):
            canvas.create_line(13 - x, 13 - y, 13 + x, 13 + y, width=3, fill=MUTED)
        canvas.create_oval(7.5, 7.5, 18.5, 18.5, fill=MUTED, outline="", width=0)
        canvas.create_oval(10.5, 10.5, 15.5, 15.5, fill=BG, outline="", width=0)
        self.enlarge(canvas)
        self.press(canvas, self.options)
        return canvas

    def row(self, parent):
        row = self.tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=4)
        return row

    def label(self, row, text, color=WHITE):
        label = self.tk.Label(row, text=text, bg=BG, fg=color, font=("Segoe UI", 9))
        label.pack(side="left", padx=(0, 6))
        return label

    def button(self, row, text, command, color=PANEL):
        button = self.chip(row, text, color, command)
        button.configure(padx=10, pady=4)
        button.pack(side="left", padx=(0, 6))
        return button

    def menu(self, row, variable, options, command):
        menu = self.tk.OptionMenu(row, variable, *options, command=command)
        menu.configure(
            bg=PANEL, fg=WHITE, activebackground=EDGE, activeforeground=WHITE,
            highlightthickness=0, bd=0,
        )  # fmt: skip
        menu.pack(side="left", padx=(0, 6))

    def input(self, parent, width=10, mask=False):
        box = self.tk.Entry(
            parent,
            width=width,
            show="•" if mask else "",
            bg=PANEL,
            fg=WHITE,
            insertbackground=MINT,
            disabledbackground=BG,
            disabledforeground=MUTED,
            relief="flat",
            highlightthickness=0,
        )
        box.bind("<Button-1>", self.focus)
        return box

    def field(self, row, width, mask=False):
        box = self.input(row, width, mask)
        box.pack(side="left", fill="x", expand=True, ipady=4)
        return box

    # --- shape and position --------------------------------------------------------------

    def arrange(self):
        """Show the orb or the pill, with the popover above it when there is one."""
        for part in (self.orb, self.pill, self.gap, self.panel):
            part.pack_forget()
        self.popover = not self.collapsed and bool(self.settings or self.prompt)
        if self.animating and (self.collapsed or self.popover or self.c.busy):
            self.finish_expansion()
        if self.popover:
            self.panel.pack(fill="x")
            self.gap.pack(fill="x")
        (self.orb if self.collapsed else self.pill).pack()
        self.layout()

    def layout(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        self.root.geometry(f"+{max(0, self.right - w)}+{max(0, self.bottom - h)}")
        if self.win:
            row = self.px(PILL_HEIGHT)
            boxes = [(0, h - row, w, h, row)]
            if self.popover:
                boxes.append((0, 0, w, h - row - self.px(POPOVER_GAP), self.px(24)))
            self.win.shape(boxes)

    def drag(self, widget, click):
        """Move the window by dragging ``widget``. A press without a drag is a click."""

        def start(e):
            self.finish_expansion()
            self.dragging = True
            self.hover = None
            self.origin = e.x_root, e.y_root, self.right, self.bottom

        def move(e):
            x, y, r, b = self.origin
            self.right = min(
                self.root.winfo_screenwidth(), max(self.root.winfo_width(), r + e.x_root - x)
            )
            self.bottom = min(
                self.root.winfo_screenheight(), max(self.root.winfo_height(), b + e.y_root - y)
            )
            self.layout()

        def end(e):
            self.dragging = False
            self.used = time.monotonic()
            if abs(e.x_root - self.origin[0]) + abs(e.y_root - self.origin[1]) < 5:
                click()

        widget.bind("<Button-1>", start)
        widget.bind("<B1-Motion>", move)
        widget.bind("<ButtonRelease-1>", end)

    def rest(self, on_orb):
        self.hover = time.monotonic() if on_orb and not self.dragging else None

    def point(self, inside):
        self.inside = inside

    def expand(self):
        self.used = time.monotonic()
        self.hover = None
        if self.collapsed:
            self.collapsed = False
            self.opened = self.used
            if not (self.c.busy or self.prompt or self.settings):
                self.animating = True
                self.pill.configure(width=self.px(ORB_SIZE))
                self.root.after(16, self.animate)
            self.arrange()

    def finish_expansion(self):
        if self.animating:
            self.animating = False
            self.pill.configure(width=self.px(PILL_WIDTH))

    def animate(self):
        if not self.animating:
            return
        progress = min(1.0, (time.monotonic() - self.opened) / 0.15)
        if progress >= 1 or self.c.busy:
            self.finish_expansion()
        else:
            width = PILL_WIDTH - (PILL_WIDTH - ORB_SIZE) * (1 - progress) ** 3
            self.pill.configure(width=self.px(width))
            self.root.after(16, self.animate)
        self.layout()

    def collapse(self):
        """Back to the orb. A running task keeps the pill, and with it Stop, in sight."""
        if self.c.busy or self.collapsed:
            return
        self.dismiss()
        self.c.status = PLACEHOLDER
        self.collapsed = True
        self.arrange()

    def escape(self):
        if self.c.listening:
            self.c.stop()
        elif self.settings:
            self.dismiss()
        else:
            self.collapse()

    # --- input ---------------------------------------------------------------------------

    def safe(self, fn):
        try:
            fn()
        except (
            OSError,
            ValueError,
            RuntimeError,
            ApiError,
            subprocess.SubprocessError,
        ) as error:
            self.c.status = str(error)

    def asking(self):
        return bool(self.prompt and self.prompt["kind"] == "question")

    def focus(self, event):
        if self.win:
            return self.win.edit(event)
        # A window without a frame gets no keyboard focus from the window manager.
        event.widget.focus_force()

    def edit(self):
        if self.settings or (self.c.busy and not self.asking()):
            return
        self.show_entry(True)
        self.focus(SimpleNamespace(widget=self.entry))

    def leave_entry(self):
        if not self.entry.get() and not self.asking():
            self.show_entry(False)

    def show_entry(self, shown):
        self.editing = shown
        if shown:
            self.entry.configure(state="normal")
            self.entry.place(relwidth=1, relheight=1)
        else:
            self.entry.place_forget()

    def dismiss(self):
        """Give the focus back and close whatever is open, except an unanswered question."""
        if self.win:
            self.win.release()
        if not self.asking():
            self.show_entry(False)
        if self.c.pending and self.c.pending["kind"] == "note":
            self.c.pending = None
            self.show_prompt(None)
        if self.settings:
            self.settings = False
            self.c.status = PLACEHOLDER
            self.clear()
            self.arrange()

    def clear(self):
        for child in self.panel.winfo_children():
            child.destroy()

    def mic(self):
        if self.c.listening:
            return self.c.stop()
        if self.settings or self.c.busy:
            return
        self.expand()
        self.dismiss()
        self.safe(self.c.mic)

    def send(self):
        asking = self.asking()
        if self.settings or (self.c.busy and not asking):
            return
        task = self.entry.get()
        prompt = self.prompt
        self.entry.delete(0, "end")
        if asking:
            self.c.answer(prompt, task)
            self.prompt = None  # so that the empty field closes
        self.dismiss()
        if not asking:
            try:
                self.c.submit(task)
            except (OSError, ValueError, RuntimeError, ApiError):
                self.entry.insert(0, task)  # nothing ran, so keep it for another try
                raise
        else:
            self.clear()
            self.arrange()

    def toggle_mode(self):
        self.c.toggle()
        self.show_mode()
        self.c.status = (
            "Act · does it for you" if self.c.mode == ACT else "Guide · shows you each step"
        )

    def show_mode(self):
        acting = self.c.mode == ACT
        self.mode.configure(text="Act" if acting else "Guide", bg=TEAL if acting else PANEL)

    # --- popover -------------------------------------------------------------------------

    def set_language(self, label):
        self.c.language = voice.LANGUAGES[label]
        config.save({"language": self.c.language})
        self.c.status = "Language · " + label

    def options(self):
        if self.c.busy:
            return
        if self.settings:
            return self.dismiss()
        self.dismiss()
        current = preferences()
        self.settings = True
        self.clear()

        row = self.row(self.panel)
        self.label(row, "Language")
        language = self.tk.StringVar(
            value=next(
                (label for label, code in voice.LANGUAGES.items() if code == self.c.language),
                "Auto",
            )
        )
        self.menu(
            row,
            language,
            voice.LANGUAGES,
            lambda label: self.safe(lambda: self.set_language(label)),
        )

        def mute():
            self.c.set_tts(not self.c.speaker.enabled)
            sound.configure(text=sound_text())

        def sound_text():
            return "Spoken replies: " + ("on" if self.c.speaker.enabled else "off")

        sound = self.button(row, sound_text(), mute)

        row = self.row(self.panel)
        self.label(row, "Provider")
        selected = self.tk.StringVar(
            value=next(
                (label for label, name in PROVIDERS.items() if name == current.provider),
                "Gemini · Free tier",
            )
        )

        def choose(label):
            name = PROVIDERS[label]
            key.delete(0, "end")
            model.delete(0, "end")
            model.insert(
                0, (current.model if name == current.provider else "") or PRESETS[name].model
            )
            self.c.status = {
                "ollama": "No key needed · run ollama pull qwen2.5vl",
                "gemini": "Free key · aistudio.google.com/apikey",
                "groq": "Free key · console.groq.com/keys",
                "openrouter": "openrouter.ai/keys · keep the :free suffix",
                "deepseek": "Paid · cannot see the screen, works through commands",
            }.get(name, "Paid cloud vision")

        self.menu(row, selected, PROVIDERS, choose)
        row = self.row(self.panel)
        self.label(row, "Model")
        model = self.field(row, 22)
        row = self.row(self.panel)
        self.label(row, "API key")
        key = self.field(row, 22, True)
        self.tk.Label(
            self.panel,
            text="Blank keeps the saved key. Cloud models receive your tasks, "
            "screenshots and command output.",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8),
            justify="left",
            wraplength=self.px(PILL_WIDTH - 40),
        ).pack(anchor="w")

        def save():
            name = PROVIDERS[selected.get()]
            save_provider(name, model.get(), key.get())
            self.dismiss()
            self.c.status = "Saved · " + selected.get()

        row = self.row(self.panel)
        self.button(row, "Save", save, TEAL)
        self.button(row, "Cancel", self.dismiss)
        self.button(row, "Quit GlidePilot", self.close)
        choose(selected.get())
        self.arrange()

    def show_prompt(self, p):
        if self.asking():
            self.entry.delete(0, "end")
            self.show_entry(False)
            if self.win:
                self.win.release()
        self.prompt = p
        self.settings = False
        self.clear()
        if not p:
            return self.arrange()
        self.collapsed = False
        step = p.get("step", {})
        self.message(p.get("question") or step.get("description") or "")
        for text, color in ((step.get("reason"), MUTED), (step.get("warning"), AMBER)):
            if text and text != step.get("description"):
                self.tk.Label(
                    self.panel, text=text, bg=BG, fg=color, justify="left",
                    font=("Segoe UI", 9), wraplength=self.px(PILL_WIDTH - 40),
                ).pack(anchor="w", pady=(4, 0))  # fmt: skip
        row = self.row(self.panel)
        if p["kind"] in {"plan", "note"}:
            self.button(row, "Dismiss", self.c.stop if p["kind"] == "plan" else self.dismiss)
        elif p["kind"] == "approval":
            self.button(row, "Approve", lambda: self.c.answer(p, True), TEAL)
            self.button(row, "Deny", lambda: self.c.answer(p, False))
        elif p["kind"] == "guide":
            self.button(row, "I've done this", lambda: self.c.answer(p, True), TEAL)
        else:
            self.label(row, "Type your answer below and press Enter", MINT)
            self.entry.delete(0, "end")
            self.show_entry(True)
        self.arrange()

    def message(self, text):
        """Selectable text that scrolls, so that a long script can be read in full."""
        lines = sum(1 + len(line) // 50 for line in text.splitlines()) or 1
        box = self.tk.Text(
            self.panel, width=10, height=min(lines, 9), wrap="word", bg=BG, fg=WHITE,
            relief="flat", highlightthickness=0, font=("Segoe UI", 10), cursor="arrow",
        )  # fmt: skip
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.pack(fill="x")
        if lines > 9:
            self.label(self.row(self.panel), "Scroll to read all of it", MUTED)

    # --- clock ---------------------------------------------------------------------------

    def tick(self):
        try:
            self.refresh()
        finally:  # an unexpected error must not freeze the widget and its Stop button
            self.root.after(50, self.tick)

    def refresh(self):
        self.safe(self.c.poll)
        if self.win:
            pressed = self.win.hotkey()
            if pressed and not self.down:
                self.mic()
            self.down = pressed
        if self.prompt != self.c.pending:
            self.show_prompt(self.c.pending)
        now, busy = time.monotonic(), self.c.busy
        if busy != self.busy_shown:
            # Stop takes the place of the mode, which cannot change during a run.
            self.busy_shown = busy
            shown, hidden = (self.stop, self.mode) if busy else (self.mode, self.stop)
            hidden.pack_forget()
            shown.pack(side="right", padx=(0, 4))
        self.ticker.configure(text=" ".join(self.c.status.split())[:160])
        self.pulse(now)
        if busy or self.prompt or (self.hover and now - self.hover >= HOVER_SECONDS):
            self.expand()
        if any(
            (
                self.dragging,
                self.settings,
                self.editing,
                self.inside,
                self.c.status != self.seen,
            )
        ):
            self.used, self.seen = now, self.c.status
        if not self.collapsed and now - self.used >= IDLE_SECONDS:
            self.collapse()

    def close(self):
        self.c.close()
        self.root.destroy()


def first_instance() -> bool:
    """Two widgets would both answer the hotkey and run every command twice."""
    global _instance
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _instance = kernel.CreateMutexW(None, False, "Local\\GlidePilotWidget")
    return ctypes.get_last_error() != 183  # type: ignore[attr-defined]  # ALREADY_EXISTS


_instance = None  # Windows releases the mutex when this process ends


def main() -> int:
    # pythonw has no console, and libraries that print progress would crash on None.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    if sys.platform == "win32":
        from glidepilot.platform.win32 import enable_dpi_awareness

        if not first_instance():
            return 0
        enable_dpi_awareness()
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    try:
        Widget(root)
    except config.ConfigError as error:
        # Started from a shortcut there is no terminal to show this in.
        root.withdraw()
        messagebox.showerror("GlidePilot", str(error))
        root.destroy()
        return 1
    root.mainloop()
    return 0
