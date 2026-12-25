"""Local web server: the desktop UI and the remote for phones on the same Wi-Fi.

Every endpoint except the page itself, health and pairing needs a bearer token. The
token travels in a header that browsers never attach on their own, so other websites
cannot drive this server.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlsplit

from glidepilot import __version__
from glidepilot.agent import ACT, MODES, Agent, RunResult, Step
from glidepilot.audit import AuditLog
from glidepilot.config import Config
from glidepilot.geometry import fit_within
from glidepilot.platform.base import Desktop, EncodedImage, PlatformError
from glidepilot.providers.base import VisionProvider
from glidepilot.safety import StopController

MAX_BODY = 64 * 1024
MAX_TASK = 4000
MAX_STEPS_KEPT = 200
LONG_POLL_SECONDS = 20.0
PREVIEW_SIDE = 1280


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# --- access ---------------------------------------------------------------------------


class Access:
    """Bearer tokens plus a short-lived pairing PIN for the local network."""

    MAX_FAILURES = 5
    LOCKOUT_SECONDS = 60.0

    def __init__(
        self,
        lan: bool,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_new_pin: Callable[[str], None] | None = None,
    ) -> None:
        self.lan = lan
        self.local_token = secrets.token_urlsafe(32)
        self._digests = {self._digest(self.local_token): True}
        self._clock = clock
        self._on_new_pin = on_new_pin
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0
        self.pin = self._make_pin() if lan else ""

    @staticmethod
    def _make_pin() -> str:
        return f"{secrets.randbelow(10**6):06d}"

    @staticmethod
    def _digest(token: str) -> bytes:
        return hashlib.sha256(token.encode()).digest()

    def _rotate(self) -> None:
        self.pin = self._make_pin()
        self._failures = 0
        if self._on_new_pin:
            self._on_new_pin(self.pin)

    def pair(self, pin: str) -> str:
        """Exchange the PIN for a token.

        Wrong guesses are counted for the whole network, not per address, so more
        devices do not buy an attacker more guesses. A PIN works once.
        """
        with self._lock:
            if not self.lan:
                raise ApiError(403, "Pairing is off. Start with: glidepilot serve --lan")
            wait = self._locked_until - self._clock()
            if wait > 0:
                raise ApiError(
                    429, f"Too many wrong PINs. Try again in {int(wait) + 1} seconds."
                )
            if not hmac.compare_digest(pin.encode(), self.pin.encode()):
                self._failures += 1
                if self._failures >= self.MAX_FAILURES:
                    self._locked_until = self._clock() + self.LOCKOUT_SECONDS
                    self._rotate()
                raise ApiError(403, "That PIN is not right. Check the PIN on your computer.")
            token = secrets.token_urlsafe(32)
            self._digests[self._digest(token)] = False
            self._rotate()
            return token

    def check(self, header: str | None) -> bool:
        """Return whether the token belongs to this computer; raise if it is not valid."""
        scheme, _, token = (header or "").partition(" ")
        if scheme.lower() == "bearer" and token:
            digest = self._digest(token.strip())
            with self._lock:
                if digest in self._digests:
                    return self._digests[digest]
        raise ApiError(401, "Not connected. Pair this device again.")


# --- runs -----------------------------------------------------------------------------


class _Pending:
    def __init__(self, kind: str, data: dict[str, Any]) -> None:
        self.id = secrets.token_hex(8)
        self.kind = kind
        self.data = data
        self.answered = threading.Event()
        self.value: Any = None


class RunManager:
    """Owns the single active run and is its ``Channel`` to every connected browser."""

    def __init__(
        self,
        desktop: Desktop,
        provider: VisionProvider,
        config: Config,
        agent: Callable[..., Agent] = Agent,
    ) -> None:
        self._desktop = desktop
        self._provider = provider
        self._config = config
        self._agent = agent  # called with the same arguments as ``Agent``
        self._changed = threading.Condition()
        self._version = 0
        self._thread: threading.Thread | None = None
        self._stop: StopController | None = None
        self._pending: _Pending | None = None
        self._running = False
        self._phase = "idle"
        self._task = ""
        self._mode = ACT
        self._steps: list[dict[str, Any]] = []
        self._result: dict[str, Any] | None = None

    # Commands from browsers.

    def start(self, task: str, mode: str) -> None:
        task = task.strip()
        if not task:
            raise ApiError(400, "Say what you want done first.")
        if len(task) > MAX_TASK:
            raise ApiError(400, f"The task is longer than {MAX_TASK} characters.")
        if mode not in MODES:
            raise ApiError(400, "The mode must be act or guide.")
        with self._changed:
            if self._running:
                raise ApiError(409, "A task is already running. Stop it first.")
            audit = AuditLog()
            stop = StopController()
            self._stop, self._running = stop, True
            self._phase, self._task, self._mode = "starting", task, mode
            self._steps, self._result, self._pending = [], None, None
            agent = self._agent(self._desktop, self._provider, self, self._config, stop, audit)
            self._thread = threading.Thread(
                target=self._work,
                args=(agent, audit, task, mode),
                name="glidepilot-run",
                daemon=True,
            )
            self._bump()
            self._thread.start()

    def _work(self, agent: Agent, audit: AuditLog, task: str, mode: str) -> None:
        result = RunResult("error", "The run ended unexpectedly.", 0)
        try:
            result = agent.run(task, mode)
        finally:
            audit.close()
            with self._changed:
                self._running, self._phase, self._pending = False, "idle", None
                self._result = {"status": result.status, "message": result.message}
                self._bump()

    def stop(self, message: str = "Stopped from the remote.") -> bool:
        with self._changed:
            stop = self._stop if self._running else None
            if stop:
                self._phase = "stopping"
                self._bump()
        return stop.stop(message) if stop else False

    def join(self, timeout: float) -> None:
        if self._thread:
            self._thread.join(timeout)

    def resolve(self, pending_id: str, kind: str, value: Any) -> None:
        """Answer the open request. The id keeps a late tap from approving a newer step."""
        with self._changed:
            pending = self._pending
            if pending is None or pending.id != pending_id or pending.kind != kind:
                raise ApiError(409, "That request is no longer open.")
            pending.value = value
            self._pending = None
            self._bump()
            pending.answered.set()

    # Channel, called from the run's thread.

    def _request(self, kind: str, data: dict[str, Any], timeout: float | None) -> Any:
        assert self._stop is not None
        pending = _Pending(kind, data)
        with self._changed:
            self._pending = pending
            self._bump()
        try:
            answered = self._stop.wait_for(pending.answered, timeout)
        finally:
            with self._changed:
                if self._pending is pending:
                    self._pending = None
                    self._bump()
        # An answer can land in the instant between the timeout and the cleanup above.
        return pending.value if answered or pending.answered.is_set() else None

    def approve(self, step: Step) -> bool:
        return (
            self._request("approval", {"step": step.to_dict()}, self._config.approval_timeout)
            is True
        )

    def ask(self, question: str) -> str:
        return str(self._request("question", {"question": question}, None) or "")

    def guide(self, step: Step) -> None:
        self._request("guide", {"step": step.to_dict()}, None)

    def emit(self, event: str, data: dict[str, Any]) -> None:
        with self._changed:
            if event == "thinking":
                self._phase = "thinking"
            elif event == "step":
                self._phase = "acting"
                self._steps.append({**data, "outcome": "pending"})
                del self._steps[:-MAX_STEPS_KEPT]
            elif event == "question":
                self._steps.append(
                    {
                        "number": data["step"],
                        "description": data["question"],
                        "outcome": "asked",
                    }
                )
            elif self._steps:
                last = self._steps[-1]
                if event == "executed":
                    last["outcome"] = "done"
                elif event == "guided":
                    last["outcome"] = "shown"
                elif event == "step_failed":
                    last.update(outcome="failed", note=data["error"])
                elif event == "step_discarded":
                    last.update(outcome="skipped", note=data["reason"])
                elif event == "approval":
                    last["outcome"] = "approved" if data["approved"] else "refused"
            self._bump()

    # State for browsers.

    def _bump(self) -> None:
        self._version += 1
        self._changed.notify_all()

    def snapshot(self, since: int = -1, wait: float = 0.0) -> dict[str, Any]:
        with self._changed:
            if wait > 0:
                self._changed.wait_for(lambda: self._version != since, timeout=wait)
            pending = self._pending
            return {
                "version": self._version,
                "running": self._running,
                "phase": self._phase,
                "task": self._task,
                "mode": self._mode,
                "steps": [dict(s) for s in self._steps],
                "pending": pending and {"id": pending.id, "kind": pending.kind, **pending.data},
                "result": self._result,
                "provider": self._provider.name,
                "model": self._provider.model,
                "local_model": self._provider.is_local,
            }


class Preview:
    """Live screenshots for browsers, shared between them and limited in rate."""

    def __init__(self, desktop: Desktop, max_age: float = 0.4) -> None:
        self._desktop = desktop
        self._max_age = max_age
        self._lock = threading.Lock()
        self._image: EncodedImage | None = None
        self._taken = 0.0

    def get(self) -> EncodedImage:
        with self._lock:
            if self._image is None or time.monotonic() - self._taken > self._max_age:
                frame = self._desktop.capture.grab()
                self._image = frame.encode(
                    fit_within(frame.width, frame.height, PREVIEW_SIDE), 70
                )
                self._taken = time.monotonic()
            return self._image


# --- HTTP ----------------------------------------------------------------------------


def load_page() -> tuple[bytes, str]:
    """The page and a Content-Security-Policy that allows only its own inline code."""
    page = files("glidepilot").joinpath("web/index.html").read_bytes()

    def hashes(tag: bytes) -> str:
        blocks = re.findall(rb"<" + tag + rb">(.*?)</" + tag + rb">", page, re.DOTALL)
        digests = (base64.b64encode(hashlib.sha256(b).digest()).decode() for b in blocks)
        return " ".join(f"'sha256-{d}'" for d in digests)

    policy = (
        f"default-src 'none'; script-src {hashes(b'script')}; style-src {hashes(b'style')}; "
        "img-src blob: data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )
    return page, policy


def host_allowed(header: str, names: frozenset[str]) -> bool:
    """Accept addresses and this computer's own names.

    A DNS-rebinding page arrives with the attacker's domain here and is turned away.
    """
    try:
        host = urlsplit(f"//{header}").hostname or ""
    except ValueError:
        return False
    if host in names:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, SO_REUSEADDR would let a second copy silently share the port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(
        self,
        address: tuple[str, int],
        runs: RunManager,
        preview: Preview,
        access: Access,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        self.runs = runs
        self.preview = preview
        self.access = access
        self.secure = tls is not None
        self.page, self.policy = load_page()
        name = socket.gethostname().lower()
        self.names = frozenset({"localhost", name, f"{name.removesuffix('.local')}.local"})
        super().__init__(address, Handler)
        if tls:
            # The handshake runs in each connection's own thread; doing it on accept
            # would let one silent client block everybody, including Stop.
            self.socket = tls.wrap_socket(
                self.socket, server_side=True, do_handshake_on_connect=False
            )

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def handle_error(self, request: Any, client_address: Any) -> None:
        error = sys.exc_info()[1]
        if not isinstance(
            error, (OSError, TimeoutError)
        ):  # phones drop connections all the time
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    server_version = "GlidePilot"
    sys_version = ""
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._handle(self._get)

    def do_POST(self) -> None:
        self._handle(self._post)

    def _handle(self, route: Callable[[str], None]) -> None:
        try:
            if not host_allowed(self.headers.get("Host", ""), self.server.names):
                raise ApiError(
                    403, "Open GlidePilot through its address or this computer's name."
                )
            route(urlsplit(self.path).path)
        except ApiError as error:
            # The request body may be unread, so this connection cannot be reused.
            self.close_connection = True
            self._json(error.status, {"error": error.message})
        except PlatformError as error:
            self._json(503, {"error": str(error)})

    # Routes.

    def _get(self, path: str) -> None:
        if path == "/":
            self._send(
                200, "text/html; charset=utf-8", self.server.page,
                {"Content-Security-Policy": self.server.policy},
            )  # fmt: skip
        elif path == "/api/health":
            self._json(200, {"name": "glidepilot", "version": __version__,
                             "pairing": self.server.access.lan})  # fmt: skip
        elif path == "/api/state":
            local = self._authorize()
            query = parse_qs(urlsplit(self.path).query)
            since, wait = self._number(query, "since", -1), self._number(query, "wait", 0)
            state = self.server.runs.snapshot(int(since), min(max(wait, 0), LONG_POLL_SECONDS))
            if local and self.server.access.lan:
                scheme = "https" if self.server.secure else "http"
                state["pairing"] = {
                    "url": f"{scheme}://{lan_address()}:{self.server.port}",
                    "pin": self.server.access.pin,
                }
            self._json(200, state)
        elif path == "/api/screen":
            self._authorize()
            image = self.server.preview.get()
            self._send(200, image.mime, image.data)
        else:
            raise ApiError(404, "Not found.")

    def _post(self, path: str) -> None:
        origin = self.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != self.headers.get("Host"):
            raise ApiError(403, "Cross-site requests are not allowed.")
        if path == "/api/pair":
            pin = self._body().get("pin")
            if not isinstance(pin, str):
                raise ApiError(400, "Enter the 6-digit PIN.")
            self._json(200, {"token": self.server.access.pair(pin.strip())})
            return
        self._authorize()
        runs = self.server.runs
        if path == "/api/stop":
            # Acted on before the body is read: nothing may delay a stop.
            self._json(200, {"stopped": runs.stop()}, close=True)
            return
        body = self._body()
        if path == "/api/task":
            runs.start(self._text(body, "task"), self._text(body, "mode"))
        elif path == "/api/approve":
            if not isinstance(body.get("approve"), bool):
                raise ApiError(400, '"approve" must be true or false.')
            runs.resolve(self._text(body, "id"), "approval", body["approve"])
        elif path == "/api/answer":
            runs.resolve(
                self._text(body, "id"), "question", self._text(body, "text")[:MAX_TASK]
            )
        elif path == "/api/next":
            runs.resolve(self._text(body, "id"), "guide", True)
        else:
            raise ApiError(404, "Not found.")
        self._json(200, {"ok": True})

    # Helpers.

    def _authorize(self) -> bool:
        return self.server.access.check(self.headers.get("Authorization"))

    @staticmethod
    def _number(query: dict[str, list[str]], name: str, default: float) -> float:
        try:
            value = float(query[name][0])
        except (KeyError, ValueError):
            return default
        return value if abs(value) < 1e15 else default

    @staticmethod
    def _text(body: dict[str, Any], name: str) -> str:
        value = body.get(name)
        if not isinstance(value, str):
            raise ApiError(400, f'"{name}" must be text.')
        return value

    def _body(self) -> dict[str, Any]:
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "Send JSON.")
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit():
            raise ApiError(411, "Content-Length is required.")
        if int(length) > MAX_BODY:
            raise ApiError(413, "The request is too large.")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            raise ApiError(400, "The request is not valid JSON.") from None
        if not isinstance(body, dict):
            raise ApiError(400, "The request must be a JSON object.")
        return body

    def _json(self, status: int, data: dict[str, Any], close: bool = False) -> None:
        if close:
            self.close_connection = True
        self._send(status, "application/json", json.dumps(data).encode())

    def _send(
        self, status: int, kind: str, data: bytes, headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)


def lan_address() -> str:
    """This computer's address on the local network. Sends no packets."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])
        except OSError:
            return "127.0.0.1"


def tls_context(certificate: str, key: str | None) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    return context
