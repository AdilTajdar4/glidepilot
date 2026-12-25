"""The ``glidepilot`` command."""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import ssl
import sys
import threading
import webbrowser
from typing import Any

from glidepilot import __version__
from glidepilot import config as settings
from glidepilot.agent import ACT, GUIDE, Agent
from glidepilot.audit import AuditLog
from glidepilot.config import Config, ConfigError
from glidepilot.console import ConsoleChannel, LineReader
from glidepilot.doctor import print_report, run_checks
from glidepilot.platform.base import PlatformError
from glidepilot.platform.desktop import open_desktop
from glidepilot.providers import PRESETS, ProviderError, create_provider, find_key
from glidepilot.safety import StopController

EXIT_CODES = {"done": 0, "failed": 1, "error": 1, "stopped": 130, "takeover": 130}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="glidepilot",
        description="Free, open-source desktop computer-use agent with your own vision model.",
    )
    parser.add_argument("--version", action="version", version=f"glidepilot {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    model = argparse.ArgumentParser(add_help=False)
    group = model.add_argument_group("model")
    group.add_argument("--provider", choices=list(PRESETS), help="model backend")
    group.add_argument("--model", help="model name")
    group.add_argument("--base-url", help="server address")

    desktop = argparse.ArgumentParser(add_help=False)
    group = desktop.add_argument_group("run limits")
    group.add_argument("--max-steps", type=int, help="stop after this many steps (default 40)")
    group.add_argument("--monitor", type=int, help="which monitor to use, from 1 (default 1)")
    group.add_argument(
        "--no-overlay", action="store_true", help="no on-screen highlight in guide mode"
    )

    run = commands.add_parser("run", parents=[model, desktop], help="carry out one task")
    run.add_argument("task", nargs="*", help="what to do, in plain words")
    run.add_argument("--mode", choices=(ACT, GUIDE), default=ACT,
                     help="act: do it; guide: only point at each step")  # fmt: skip
    run.add_argument(
        "--voice", action="store_true", help="speak the task (needs the voice extra)"
    )

    commands.add_parser("widget", help="open the floating voice widget")
    serve = commands.add_parser(
        "serve", parents=[model, desktop], help="start the web UI and phone remote"
    )
    serve.add_argument("--port", type=int, default=8760)
    serve.add_argument(
        "--lan", action="store_true", help="let phones on this network pair with a PIN"
    )
    serve.add_argument("--tls-cert", metavar="FILE", help="serve HTTPS with this certificate")
    serve.add_argument("--tls-key", metavar="FILE", help="private key of the certificate")
    serve.add_argument("--no-browser", action="store_true", help="do not open a browser window")

    commands.add_parser(
        "doctor", parents=[model], help="check screen, input, permissions and model"
    )

    providers = commands.add_parser("providers", help="list model backends or pick the default")
    providers.add_argument(
        "--use", choices=list(PRESETS), help="make this the default provider"
    )
    providers.add_argument("--model", help="with --use: the default model")
    providers.add_argument("--base-url", help="with --use: the server address")
    return parser


def _load(args: argparse.Namespace) -> Config:
    names = ("provider", "model", "base_url", "max_steps", "monitor")
    overrides: dict[str, Any] = {name: getattr(args, name, None) for name in names}
    if getattr(args, "no_overlay", False):
        overrides["overlay"] = False
    return settings.load(overrides)


def cmd_run(args: argparse.Namespace) -> int:
    config = _load(args)
    provider = create_provider(config)
    task = " ".join(args.task).strip()
    if args.voice:
        from glidepilot.voice import record, transcribe

        task = transcribe(record(), language=config.language)
        print(f'Heard: "{task}"')
        if input("Start this task? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    if not task:
        print('Say what to do, for example: glidepilot run "open notepad and write a haiku"')
        return 2
    provider.check()
    desktop = open_desktop(config.monitor, config.input_backend)

    stop = StopController()
    signal.signal(signal.SIGINT, lambda *_: stop.stop("Stopped with Ctrl+C."))
    reader = LineReader()
    channel = ConsoleChannel(stop, config.approval_timeout, reader)
    audit = AuditLog()
    print(f"{provider.name}, {provider.model}, {args.mode} mode")
    if args.mode == ACT:
        print("Let go of the mouse. Move it or press Esc twice to take over.")
    result = Agent(desktop, provider, channel, config, stop, audit).run(task, args.mode)
    audit.close()
    print(f"\n{result.status.capitalize()}: {result.message}")
    print(f"Log: {audit.path}")
    code = EXIT_CODES.get(result.status, 3)
    if reader.active:
        # A thread is still blocked reading stdin; a normal exit could hang on it.
        sys.stdout.flush()
        os._exit(code)
    return code


def cmd_serve(args: argparse.Namespace) -> int:
    from glidepilot.server import Access, Preview, RunManager, Server, lan_address, tls_context

    config = _load(args)
    if args.tls_key and not args.tls_cert:
        raise ConfigError("--tls-key needs --tls-cert")
    provider = create_provider(config)
    desktop = open_desktop(config.monitor, config.input_backend)
    desktop.capture.grab()  # fail now, with a clear message, rather than in the browser
    try:
        tls = tls_context(args.tls_cert, args.tls_key) if args.tls_cert else None
    except (OSError, ssl.SSLError) as error:
        raise ConfigError(f"cannot load the certificate: {error}") from error

    access = Access(
        args.lan, on_new_pin=lambda pin: print(f"New pairing PIN: {pin}", flush=True)
    )
    runs = RunManager(desktop, provider, config)
    address = ("0.0.0.0" if args.lan else "127.0.0.1", args.port)
    try:
        server = Server(address, runs, Preview(desktop), access, tls)
    except (OSError, OverflowError) as error:
        raise ConfigError(f"cannot listen on port {args.port}: {error}") from error

    scheme = "https" if tls else "http"
    local_url = f"{scheme}://localhost:{server.port}/#token={access.local_token}"
    print(f"GlidePilot {__version__} with {provider.name}, {provider.model}")
    print(f"On this computer: {local_url}")
    if args.lan:
        print(f"On your phone:    {scheme}://{lan_address()}:{server.port}")
        print(f"Pairing PIN:      {access.pin}")
        if not tls:
            print(
                "Traffic is not encrypted without --tls-cert. Use only on a network you trust."
            )
    try:
        provider.check()
    except ProviderError as error:
        print(f"Warning: {error}")
    print("Press Ctrl+C to quit.", flush=True)

    quit_event = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: quit_event.set())
    threading.Thread(target=server.serve_forever, name="glidepilot-http", daemon=True).start()
    if not args.no_browser:
        webbrowser.open(local_url)
    while not quit_event.wait(0.5):
        pass
    runs.stop("GlidePilot was closed.")
    runs.join(3)
    server.shutdown()
    server.server_close()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    return print_report(run_checks(_load(args)))


def cmd_providers(args: argparse.Namespace) -> int:
    if args.use:
        return _use_provider(args)
    if args.model or args.base_url:
        raise ConfigError("--model and --base-url need --use")
    config = settings.load()
    for preset in PRESETS.values():
        key, source = find_key(preset, config)
        if key:
            state = f"key from {source}"
        elif preset.key_required:
            state = f"needs {preset.key_env}"
        else:
            state = "no key needed"
        current = preset.name == config.provider
        model = (config.model if current else "") or preset.model or "set with --model"
        print(f"{'*' if current else ' '} {preset.name:<11} {model:<27} {state}")
        print(f"  {'':<11} {preset.cost}")
    print("\n* is the default. Change it with: glidepilot providers --use gemini")
    return 0


def _use_provider(args: argparse.Namespace) -> int:
    preset = PRESETS[args.use]
    config = settings.load()
    changes: dict[str, Any] = {
        "provider": args.use, "model": args.model or "", "base_url": args.base_url or "",
    }  # fmt: skip
    key, _ = find_key(preset, config)
    if preset.key_required and not key and sys.stdin.isatty():
        entered = getpass.getpass(f"{preset.name} API key (input is hidden): ").strip()
        if entered:
            changes["api_keys"] = {**config.api_keys, preset.name: entered}
    path = settings.save(changes)
    print(f"Default provider: {preset.name}. Saved in {path}")
    print("Check it with: glidepilot doctor")
    return 0


def cmd_widget(args: argparse.Namespace) -> int:
    from glidepilot.corner_app import main

    return main()


COMMANDS = {
    "widget": cmd_widget,
    "run": cmd_run, "serve": cmd_serve, "doctor": cmd_doctor, "providers": cmd_providers,
}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # legacy Windows code pages
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (ConfigError, PlatformError, ProviderError) as error:
        print(f"glidepilot: {error}", file=sys.stderr)
        return 1
    except RuntimeError as error:
        from glidepilot.voice import VoiceError

        if not isinstance(error, VoiceError):
            raise
        print(f"glidepilot: {error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 130
