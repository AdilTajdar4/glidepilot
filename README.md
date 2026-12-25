# GlidePilot

**A free, open-source agent that operates your desktop, using a vision model you choose.**

Tell it what you want in plain words. GlidePilot looks at your screen, works out the next step, and either does it for you (**Act**) or points at it so you can do it yourself (**Guide**). It runs on Windows, macOS and Linux (X11). On iOS, iPadOS and Android, a mobile browser can act as a remote controller for a Windows, macOS or Linux (X11) PC. View the desktop, submit tasks, review approvals and request a stop.

- **Free software.** No GlidePilot account or subscription. Model providers may charge.
- **Bring your own vision model.** Choose a compatible local or cloud endpoint below.
- **Approval checks.** Act pauses for sensitive actions the policy detects. Detection can miss risks.
- **Small.** The core has no dependencies. Screen and mouse support is one optional extra.

> **Status: beta.** GlidePilot controls a real mouse and keyboard, and vision models make mistakes. Watch it work, and read [Safety](#safety) first.

## Windows voice widget

1. Install Python 3.10 or newer with Tcl/Tk. In PowerShell:

   ```powershell
   winget install Python.Python.3.12
   ```

2. Download GlidePilot, open a **new** PowerShell window in its folder, and run:

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\install-windows.ps1
   ```

   This creates desktop and Start Menu shortcuts. For optional local vision, install Ollama and pass `-Model qwen2.5vl` to the installer to download the model.

3. Double-click **GlidePilot** and try `Chrome kholo` in the text field. No key, cloud model or Ollama installation is needed for local commands. **Local commands execute immediately in both modes**, including typing into the previously focused app, closing windows and locking the screen. Guide and Act apply to AI tasks only. The widget starts as a small orb in the corner. Click it, rest the pointer on it or press Ctrl+Alt+M to open the command pill.

4. Choose **Language** under the gear, click the orb on the open pill or press **Ctrl+Alt+M**, wait for **Listening**, speak once and pause. Auto detects the language. For short phrases choose English, Urdu, Hindi, Arabic, Spanish, French, Chinese, German, Turkish, Brazilian Portuguese or Russian. The installer includes local Whisper recognition. First use downloads its base model. Allow Windows microphone access. A desktop-only installation without the voice extra uses installed Windows speech recognizers, with Auto following the system default.

5. For multi-step tasks choose a preset under the gear. Save a key once or leave the key field blank to reuse one. Windows protects saved keys with DPAPI. Environment overrides take priority. Cloud providers receive tasks, replies, screenshots and the output of commands. **Act** starts selected and works on your computer at once. Click it to switch to **Guide**, which only shows you each step. Review prompts and use **Stop** or double Escape to interrupt AI runs.

### The hybrid operator

In Act mode the widget does not only click. For each step the model picks the most direct way:

| Way | Used for |
|---|---|
| `shell` (PowerShell on Windows, bash elsewhere) | Opening apps, files and folders, system settings |
| `python` (a temporary script, removed afterwards) | Excel, CSV, PDF, web pages, batch work |
| `mouse`, `type`, `hotkey`, `scroll` | Things inside an app that no command can do |

- **It recovers.** Errors, exit codes and timeouts go back to the model, which then tries another way. A task ends after 15 steps at the latest.
- **It remembers the session.** Follow-ups such as `ab isko Excel bana kar desktop pe save kar do` or `now rename that file` refer to what was just done. The memory is gone when you close the widget.
- **It speaks.** Windows and macOS say each step aloud. Turn this off under the gear or with `GLIDEPILOT_TTS=0`. Linux stays silent.
- **It asks first.** Commands and scripts that look like they delete, send, pay, install, shut down or change security are shown to you in full and wait for **Approve**. See [Safety](#safety).

Commands run with your own user rights. Scripts can use the Python packages installed next to GlidePilot, such as `openpyxl` if you add it.

### Local commands and timing

Try `کروم کھولو`, `यूट्यूब चलाओ`, `افتح المفكرة`, `volume kam karo`, `neeche scroll karo`, `close tab`, `switch window`, `screenshot`, `type "سلام"`, `Google pe weather search karo` or `play jazz on YouTube`. Use `WhatsApp Web` for the browser and `WhatsApp App` for the installed app. Polite and spoken forms such as `please open the calculator`, `chrome ko khol dein` or `آواز کم کر دیں` work too. `search cats on YouTube` shows results instead of playing one. Say `cancel`, `ruk jao`, `رک جاؤ`, `रुक जाओ` or `توقف` to discard what you started saying. Use `band karo` to close the active window. Mute and play/pause are media toggles.

The sub-200 ms target covers matching and dispatch after transcription. Speech recognition, app startup and page loading take additional time. Searches send the query to the chosen site. YouTube playback looks up the first result in the background and falls back to search results. Browser autoplay restrictions may require a click.

### Choosing a corner widget provider

| Preset | Setup |
|---|---|
| Ollama | Free local vision. Run `ollama pull qwen2.5vl`, select Ollama and save without a key. |
| Gemini | Get a [Google AI Studio key](https://aistudio.google.com/apikey) on the [free tier](https://ai.google.dev/gemini-api/docs/pricing). Uses `gemini-3.8-flash`. |
| Groq | Get a [Groq key](https://console.groq.com/keys) on the [free plan](https://console.groq.com/docs/rate-limits). Uses `qwen/qwen3.8-27b`. |
| OpenRouter | Create a [key](https://openrouter.ai/keys) and keep [`google/gemma-4-31b-it:free`](https://openrouter.ai/google/gemma-4-31b-it%3Afree) for free vision. |
| DeepSeek | [Paid API](https://api-docs.deepseek.com/quick_start/pricing/) using `deepseek-flash`. It reads no screenshots, so it works through commands and scripts in Act mode and writes a plan in Guide mode. |

For zero API cost, keep cloud billing disabled and stay within free quotas, or choose Ollama. Availability, limits and response times vary. A cloud step can take longer than two seconds. You can edit the model ID in Settings. Check [Google retirements](https://ai.google.dev/gemini-api/docs/deprecations) and [Groq retirements](https://console.groq.com/docs/deprecations) before reusing an older Flash or Scout ID.

Drag the orb or the pill to move it. The pill closes by itself when unused, or with Esc or a right-click on its orb. **Quit** is under the gear. The shortcut uses windowless Python. You can also launch with `scripts/GlidePilot.vbs`, `scripts/start-glidepilot.bat` or `glidepilot widget`. The browser remote remains available through `glidepilot serve`.

For CLI commands in this PowerShell session, activate the installed tools by adding their directory to PATH:

```powershell
$env:Path = "$env:LOCALAPPDATA\GlidePilot\venv\Scripts;$env:Path"
```

Model downloads, memory use and step times depend on the model and hardware.

To remove it, run the same script with `-Uninstall`.

## Install on macOS or Linux

From a download of this repository:

```sh
python3 -m venv ~/.glidepilot-venv
~/.glidepilot-venv/bin/pip install ".[desktop]"
. ~/.glidepilot-venv/bin/activate
glidepilot doctor
```

- **macOS:** allow your terminal app under System Settings > Privacy & Security > **Screen Recording** and **Accessibility**. `doctor` tells you which one is missing.
- **Linux:** use an X11 ("Xorg") session; Wayland blocks this kind of control. Also run `sudo apt install python3-tk xdotool xclip`.

## Use it

```sh
glidepilot run "open notepad and write a packing list for a weekend trip"
glidepilot run --mode guide "show me how to turn on dark mode"
glidepilot serve             # web UI on this computer
glidepilot serve --lan       # the same, plus phones on your Wi-Fi
glidepilot doctor            # check screen, input, permissions and model
glidepilot providers         # list model backends and pick the default
```

`glidepilot run --voice` takes the task from your microphone and transcribes it on your computer. It needs `pip install ".[voice]"` and downloads a speech model the first time.

### Your phone as the remote

1. Run `glidepilot serve --lan`. On Windows, allow it through the firewall for **private** networks.
2. On the phone, open the address it prints.
3. Enter the 6-digit PIN. In Safari, Share > Add to Home Screen gives you an icon.

**The phone is a remote control for your computer. GlidePilot does not control iOS or Android apps.**

**Voice on a phone:** tap the microphone key on the phone's own keyboard to dictate into the task box. The page's built-in microphone button only appears on `localhost` or over HTTPS, because browsers block microphone access on plain `http://` pages. For HTTPS, make a certificate your phone trusts, for example with [mkcert](https://github.com/FiloSottile/mkcert), and pass `--tls-cert cert.pem --tls-key key.pem`. The browser's own speech service may process that audio online.

## Choose a model

| Provider | Cost | Setup |
|---|---|---|
| **Ollama** (default) | Free, on your computer | `ollama pull qwen2.5vl`. `qwen3-vl`, `llama3.2-vision` and `llava` also accept images |
| **Google Gemini** | Free tier may be available | Key from [AI Studio](https://aistudio.google.com/apikey), then `glidepilot providers --use gemini` |
| **OpenRouter** | Check current model pricing | `glidepilot providers --use openrouter` |
| **LM Studio, vLLM** | Check model and software terms | `glidepilot providers --use lmstudio --model NAME` |
| **Groq** | Free tier with limits | `glidepilot providers --use groq` |
| **OpenAI, DeepSeek, Anthropic** | Pay per use | `glidepilot providers --use anthropic` |
| Compatible vision endpoint | Depends | `glidepilot providers --use custom --base-url URL --model NAME` |

`providers --use` asks for the key and stores it in `~/.glidepilot/config.json`. An environment variable such as `GEMINI_API_KEY` works too, and takes priority.

- **Privacy:** cloud providers receive a screenshot at every step. Paired remote browsers can also see your screen, even with local inference.
- **Model names change.** Check that your provider offers the configured model and supports image input. Override defaults with `--model`.
- **Quality varies.** Small local models manage short, concrete tasks ("type this, click Save") but often do not notice that they are finished. GlidePilot then ends the run as "Stuck" after a few repeats, even though the work is done. Longer tasks need a larger model.

## How it works

```mermaid
flowchart LR
    subgraph You
        CLI[Terminal]
        WEB[Browser or phone]
    end
    subgraph Computer[Your computer]
        SRV[Web server<br>PIN and token]
        AG[Agent loop]
        CAP[Screen capture]
        POL{Safety policy}
        CTL[Mouse and keyboard]
        OV[Highlight]
        MON[Takeover monitor<br>mouse and double Esc]
        LOG[(Audit log)]
    end
    MODEL[Vision model<br>local or cloud]

    WEB <--> SRV <--> AG
    CLI <--> AG
    CAP -->|screenshot| AG
    AG <-->|image in, one JSON action out| MODEL
    AG --> POL
    POL -->|ordinary step| CTL
    POL -->|sensitive step| ASK[Ask you] -->|approved| CTL
    AG -->|Guide mode| OV
    MON -->|stop| AG
    AG --> LOG
```

The agent asks for one structured action at a time and validates the reply. It maps positions through a 0–1000 grid to the selected monitor. On Windows it requests per-monitor DPI awareness. Check alignment in Guide mode first, especially with mixed display scaling.

## Safety

**Request a stop during an Act run**

- Press **Esc twice**.
- **Move the mouse**, or push it into a screen corner.
- Tap **Stop** on the web page or phone, or press Ctrl+C in the terminal.

A stop takes effect between keystrokes, during drags, and while the model is still thinking. Every run also has a step limit (40 by default).

**Examples the approval policy looks for**

| Kind | Examples |
|---|---|
| Sending | Send, Post, Reply, Ctrl+Enter, Enter in a chat app |
| Deleting | Delete, Recycle Bin, Don't save, the Delete key |
| Paying | Buy, Checkout, Subscribe, typing a card number |
| Signing in | Password and code fields, Sign in, Authorize |
| Commands | Anything typed in a terminal, Win+R, `rm`, `del`, `sudo`, Install, Run as administrator |
| Widget commands and scripts | `rm`, `Remove-Item`, `format`, `diskpart`, `reg delete`, `shutdown`, `bcdedit`, `shutil.rmtree`, `os.remove`, uploads, mail, checkout pages, saved passwords |

Unanswered requests count as refused. After you approve, GlidePilot checks that the window and the area around the target are still the same, and drops the step if they changed. Guide mode skips the input controller.

**What this cannot promise.** The policy reads button labels, keys, typed text and the focused window. Labels come from the model, so a badly mislabeled button can slip through, and the word lists are English. Text on a web page may also try to trick the model. Do not leave GlidePilot unattended with accounts or files you cannot afford to lose.

**Commands are checked by pattern, not in a sandbox.** Commands and scripts that match no risky pattern run without asking, and a determined or confused model can write one that slips through. Files can also be overwritten without a question. Keep backups, and use Guide mode when you want to do every step yourself.

**On your network.** The server listens only on your computer unless you use `--lan`. Phones pair with a one-time PIN, and five wrong PINs lock pairing for a minute. A paired phone can see your screen and start tasks until you close GlidePilot. Without a certificate the connection is not encrypted, so use `--lan` only on Wi-Fi you trust.

**Logs.** Every step and decision is written to `~/.glidepilot/sessions/*.jsonl` on your computer. Screenshots are not saved. Text typed into password and payment fields is hidden, but your task is logged as you wrote it, so do not put passwords in it. When GlidePilot needs one, it asks.

## Settings

Optional, in `~/.glidepilot/config.json`. Each can also be an environment variable such as `GLIDEPILOT_MAX_STEPS`.

| Setting | Default | Meaning |
|---|---|---|
| `max_steps` | 40 | Steps before a run ends |
| `hybrid_max_steps` | 15 | The same for the widget in Act mode |
| `command_timeout` | 30 | Seconds before a command or script is ended |
| `tts` | true | Spoken replies of the widget |
| `monitor` | 1 | Monitor to use, starting at 1 |
| `max_image_side` | 1280 | Screenshot size for the model; larger is sharper and slower |
| `coordinates` | auto | `normalized` or `pixel`, if clicks are consistently off with an unusual model |
| `timeout` | 300 | Seconds to wait for the model |
| `approval_timeout` | 600 | Seconds before an unanswered approval counts as refused |
| `takeover_distance` | 60 | How far you must move the mouse to take over |
| `overlay` | true | On-screen highlight in Guide mode |
| `effort` | not set | Anthropic only: `low` to `max` |

## Known limits

- One monitor at a time.
- Windows does not let normal programs control windows that run as administrator, or the User Account Control prompt.
- On macOS and Linux, letters outside English are pasted through the clipboard, which replaces a copied image or file.
- Voice input on a computer's browser depends on the browser; Firefox does not offer it.

## Development

```sh
python3 -m unittest                       # from the repository, no extra packages needed
pip install -e ".[desktop,dev]" && ruff check . && mypy
```

Tests use an in-memory desktop, so they never touch your mouse.

## License

[MIT License](LICENSE) © 2026 [Adil Tajdar](https://github.com/AdilTajdar4/glidepilot).

Third-party names identify compatible products only. No affiliation or endorsement is implied.
