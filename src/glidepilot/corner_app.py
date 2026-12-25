"""Floating desktop channel. Only the UI thread touches Tk."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import queue
import subprocess
import sys
import threading
from ctypes import wintypes

from glidepilot import config, fast_router, voice
from glidepilot.agent import ACT, GUIDE
from glidepilot.platform.desktop import open_desktop
from glidepilot.platform.window import wait_until
from glidepilot.providers import PRESETS, create_provider, find_key
from glidepilot.server import ApiError, RunManager

PROVIDERS = {
    "Gemini · Free tier": "gemini",
    "OpenAI": "openai",
    "Claude": "anthropic",
    "Groq · Free tier": "groq",
    "DeepSeek · Paid text": "deepseek",
    "OpenRouter · Free vision": "openrouter",
    "Ollama · Free local": "ollama",
}
BG, PANEL, WHITE, MINT, RED = "#111622", "#252e40", "#f3f6ff", "#60efd1", "#f63250"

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
                    os.path.join(
                        os.environ["SYSTEMROOT"],
                        "System32",
                        "WindowsPowerShell",
                        "v1.0",
                        "powershell.exe",
                    ),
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
        self.mode = GUIDE
        self.run = None
        self.speech = Speech()
        self.language = saved_language()
        self.local: queue.SimpleQueue[tuple[threading.Event, str, str | None]] = (
            queue.SimpleQueue()
        )
        self.launch = None
        self.listening = False
        self.status = "Ready   ·   Ctrl + Alt + M"
        self.pending = None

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
            self.speech.listen(self.language)
            self.listening = True
            self.status = "Starting microphone…"

    def _plan(self, provider, task, cancel):
        try:
            plan = provider.plan(task).strip()
            if not plan:
                raise RuntimeError("The model sent an empty plan. Try again")
            self.local.put((cancel, "Plan ready", plan))
        except Exception as error:
            self.local.put((cancel, str(error), None))

    def _open(self, command, cancel):
        try:
            result = fast_router.execute(command, cancel)
        except Exception as error:
            result = str(error)
        self.local.put((cancel, result, None))

    def submit(self, task):
        if self.busy or not task.strip():
            return
        command = fast_router.route(task)
        if command:
            if command.kind in {"open", "search", "play"}:
                self.launch = threading.Event()
                self.status = "Opening · " + command.label
                threading.Thread(
                    target=self._open, args=(command, self.launch), daemon=True
                ).start()
            else:
                self.status = fast_router.execute(command)
            return
        settings = preferences()
        if "start_delay" not in config.read_file() and not os.getenv("GLIDEPILOT_START_DELAY"):
            settings.start_delay = 0
        preset = PRESETS.get(settings.provider)
        if preset and preset.key_required and not find_key(preset, settings)[0]:
            raise config.ConfigError("Open Settings to add your " + preset.name + " key")
        provider = create_provider(settings)
        if settings.provider == "deepseek":
            self.status = "Planning…"
            self.launch = threading.Event()
            threading.Thread(
                target=self._plan, args=(provider, task, self.launch), daemon=True
            ).start()
            return
        manager = RunManager(
            open_desktop(settings.monitor, settings.input_backend), provider, settings
        )
        manager.start(task, self.mode)
        self.run = manager
        self.status = "Starting…"

    def stop(self):
        if self.pending and self.pending["kind"] == "plan":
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
            token, result, plan = self.local.get()
            if token is self.launch:
                self.status = result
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
                self.run = None
            elif self.pending:
                self.status = "Waiting for you"
            elif state["phase"] == "acting" and state["steps"]:
                self.status = state["steps"][-1]["description"]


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

    def round(self, width, height, orb, scale=1.0):
        gdi = ctypes.windll.gdi32  # type: ignore[attr-defined]
        gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
        d = height if orb else round(36 * scale)
        region = wintypes.HANDLE(gdi.CreateRoundRectRgn(0, 0, width + 1, height + 1, d, d))
        if not self.user.SetWindowRgn(self.hwnd, region, True):
            gdi.DeleteObject(region)


class Widget:
    def __init__(self, root):
        import tkinter as tk

        self.tk = tk
        self.root = root
        self.c = Controller()
        self.collapsed = self.settings = self.down = False
        self.prompt = None
        # Fonts follow the display scaling by themselves; drawings in pixels do not.
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        root.withdraw()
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
        self.bar = tk.Frame(root, bg=BG, padx=14, pady=10)
        self.orb = tk.Canvas(
            root, width=52, height=52, bg=BG, highlightthickness=0, cursor="hand2"
        )
        self.orb.create_oval(3, 3, 49, 49, outline=MINT, width=2)
        for x, y in enumerate([4, 10, 15, 8, 4]):
            self.orb.create_line(14 + x * 6, 26 - y, 14 + x * 6, 26 + y, width=3, fill=MINT)
        self.enlarge(self.orb)
        self.drag(self.orb, True)
        header = self.row(self.bar)
        grip = tk.Label(
            header,
            text="⠿  GlidePilot",
            bg=BG,
            fg=MINT,
            font=("Segoe UI", 10, "bold"),
            cursor="fleur",
        )
        grip.pack(side="left", expand=True, anchor="w")
        self.drag(grip)
        self.mode = tk.Canvas(
            header, width=110, height=30, bg=BG, highlightthickness=0, cursor="hand2"
        )
        self.mode.pack(side="left", padx=4)
        self.mode.create_line(15, 15, 95, 15, width=30, fill=PANEL, capstyle="round")
        self.mode.create_line(
            15, 15, 42, 15, width=28, fill="#126358", capstyle="round", tags="selection"
        )
        for x, label in [(29, "Guide"), (82, "Act")]:
            self.mode.create_text(x, 15, text=label, fill=WHITE, font=("Segoe UI", 9, "bold"))
        self.enlarge(self.mode)
        self.mode.bind("<Button-1>", self.select_mode)
        self.button(header, "⚙ Settings", self.options)
        self.button(header, "—", self.collapse)
        self.button(header, "✕", self.close)
        languages = self.row(self.bar)
        tk.Label(languages, text="Language", bg=BG, fg=WHITE).pack(side="left")
        self.language = tk.StringVar(
            value=next(
                (label for label, code in voice.LANGUAGES.items() if code == self.c.language),
                "Auto",
            )
        )
        menu = tk.OptionMenu(
            languages,
            self.language,
            *voice.LANGUAGES,
            command=lambda label: self.safe(lambda: self.set_language(label)),
        )
        menu.configure(bg=PANEL, fg=WHITE, highlightthickness=0, bd=0)
        menu.pack(side="left")
        tk.Label(languages, text="Local actions run in both modes", bg=BG, fg=MINT).pack(
            side="right"
        )
        self.panel = tk.Frame(self.bar, bg=BG)
        line = self.line = self.row(self.bar)
        mic = tk.Canvas(line, width=48, height=48, bg=BG, highlightthickness=0, cursor="hand2")
        mic.pack(side="left", padx=(0, 9))
        mic.create_oval(1, 1, 47, 47, fill=MINT, outline="")
        mic.create_line(24, 14, 24, 24, width=10, capstyle="round", fill=BG)
        mic.create_arc(14, 13, 34, 33, start=180, extent=180, style="arc", width=2, outline=BG)
        mic.create_line(24, 33, 24, 39, width=2, fill=BG)
        self.enlarge(mic)
        mic.bind("<ButtonRelease-1>", lambda e: self.mic())
        self.entry = self.field(line, 27)
        self.entry.bind("<Return>", lambda e: self.safe(self.send))
        self.button(line, "➜", self.send)
        self.button(line, "STOP", self.c.stop, RED)
        self.ticker = tk.Label(self.bar, bg=BG, fg="#b3c7ed", width=1, anchor="w")
        self.ticker.pack(fill="x")
        root.bind("<Escape>", lambda e: self.dismiss())
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.bar.pack()
        self.layout()
        root.attributes("-alpha", 0.97)
        self.tick()

    def set_language(self, label):
        self.c.language = voice.LANGUAGES[label]
        config.save({"language": self.c.language})
        self.c.status = "Language · " + label

    def enlarge(self, canvas):
        if self.scale == 1:
            return
        canvas.scale("all", 0, 0, self.scale, self.scale)
        for item in canvas.find_all():
            if canvas.type(item) != "text":
                width = float(canvas.itemcget(item, "width"))
                canvas.itemconfigure(item, width=width * self.scale)
        for side in ("width", "height"):
            canvas.configure({side: round(float(canvas[side]) * self.scale)})

    def select_mode(self, event):
        if (event.x >= 55 * self.scale) != (self.c.mode == ACT):
            self.c.toggle()
        acting = self.c.mode == ACT
        ends = (68, 15, 95, 15) if acting else (15, 15, 42, 15)
        self.mode.coords("selection", *(value * self.scale for value in ends))
        self.mode.itemconfigure("selection", fill="#96304a" if acting else "#126358")

    def row(self, parent):
        row = self.tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=4)
        return row

    def button(self, row, text, command, color=PANEL):
        b = self.tk.Button(
            row,
            text=text,
            command=lambda: self.safe(command),
            bg=color,
            fg=WHITE,
            activebackground="#405171",
            activeforeground=WHITE,
            relief="flat",
            bd=0,
            padx=9,
            pady=5,
            cursor="hand2",
            takefocus=False,
        )
        b.pack(side="left", padx=2)
        return b

    def field(self, row, width, mask=False):
        box = self.tk.Entry(
            row,
            width=width,
            show="•" if mask else "",
            bg=PANEL,
            fg=WHITE,
            insertbackground=MINT,
            disabledbackground=BG,
            disabledforeground="#8794b0",
            relief="flat",
        )
        box.pack(side="left", fill="x", expand=True, ipady=7, padx=3)
        if self.win:
            box.bind("<Button-1>", self.win.edit)
        return box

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

    def layout(self):
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        self.root.geometry(f"+{max(0, self.right - w)}+{max(0, self.bottom - h)}")
        if self.win:
            self.win.round(w, h, self.collapsed, self.scale)

    def drag(self, widget, orb=False):
        def start(e):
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
            if orb and abs(e.x_root - self.origin[0]) + abs(e.y_root - self.origin[1]) < 5:
                self.collapse()

        widget.bind("<Button-1>", start)
        widget.bind("<B1-Motion>", move)
        widget.bind("<ButtonRelease-1>", end)

    def collapse(self):
        if self.c.busy:
            return
        self.dismiss()
        self.collapsed = not self.collapsed
        self.bar.pack_forget()
        self.orb.pack_forget()
        (self.orb if self.collapsed else self.bar).pack()
        self.layout()

    def dismiss(self):
        if self.win:
            self.win.release()
        if self.settings:
            self.settings = False
            self.clear()

    def clear(self):
        for child in self.panel.winfo_children():
            child.destroy()
        self.panel.pack_forget()
        self.layout()

    def options(self):
        if self.c.busy:
            return
        if self.settings:
            return self.dismiss()
        current = preferences()
        self.panel.pack(fill="x", before=self.line)
        self.settings = True
        row = self.row(self.panel)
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
                "deepseek": "Paid · text planning only",
            }.get(name, "Paid cloud vision")

        menu = self.tk.OptionMenu(row, selected, *PROVIDERS, command=choose)
        menu.configure(bg=PANEL, fg=WHITE, highlightthickness=0, bd=0)
        menu.pack(side="left")
        model = self.field(row, 22)
        row = self.row(self.panel)
        self.tk.Label(row, text="API key", fg=WHITE, bg=BG).pack(side="left")
        key = self.field(row, 22, True)

        def save():
            name = PROVIDERS[selected.get()]
            save_provider(name, model.get(), key.get())
            self.dismiss()
            self.c.status = "Saved · " + selected.get()

        self.button(row, "Save", save)
        self.tk.Label(
            self.panel,
            text="Blank keeps key · Free tiers have limits.\nCloud vision receives tasks and screenshots.",
            bg=BG,
            fg=MINT,
            font=("Segoe UI", 9),
        ).pack()
        choose(selected.get())
        self.layout()

    def mic(self):
        if self.settings or self.c.busy:
            return
        if self.collapsed:
            self.collapse()
        self.dismiss()
        self.safe(self.c.mic)

    def send(self):
        if self.settings or (
            self.c.busy and not (self.prompt and self.prompt["kind"] == "question")
        ):
            return
        task = self.entry.get()
        self.dismiss()
        if self.prompt:
            self.c.answer(self.prompt, task)
        else:
            self.c.submit(task)
        self.entry.delete(0, "end")

    def show_prompt(self, p):
        if self.prompt and self.prompt["kind"] == "question":
            self.dismiss()
            self.entry.delete(0, "end")
        self.prompt = p
        self.clear()
        if not p:
            return
        self.panel.pack(fill="x", before=self.line)
        step = p.get("step", {})
        message = p.get("question") or "\n".join(
            filter(None, [step.get("description"), step.get("reason"), step.get("warning")])
        )
        self.tk.Label(
            self.panel,
            text=message,
            bg=BG,
            fg=WHITE,
            justify="left",
            wraplength=round(370 * self.scale),
        ).pack(anchor="w")
        row = self.row(self.panel)
        if p["kind"] == "plan":
            self.button(row, "Dismiss", self.c.stop)
        elif p["kind"] == "approval":
            self.button(row, "Approve", lambda: self.c.answer(p, True))
            self.button(row, "Deny", lambda: self.c.answer(p, False))
        elif p["kind"] == "guide":
            self.button(row, "I've done this", lambda: self.c.answer(p, True))
        else:
            self.entry.delete(0, "end")
            self.tk.Label(row, text="Reply below · sent to model", bg=BG, fg=MINT).pack()
        self.layout()

    def tick(self):
        try:
            self.refresh()
        finally:  # an unexpected error must not freeze the widget and its STOP button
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
        editable = not self.c.busy or (self.prompt and self.prompt["kind"] == "question")
        self.entry.configure(state="normal" if editable and not self.settings else "disabled")
        self.ticker.configure(text=" ".join(self.c.status.split()))

    def close(self):
        self.c.stop()
        self.c.speech.close()
        if self.c.run:
            self.c.run.join(1)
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
