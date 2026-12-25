"""The provider interface, HTTP transport and retry logic shared by all backends."""

from __future__ import annotations

import base64
import contextlib
import http.client
import ipaddress
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from glidepilot import __version__
from glidepilot.actions import (
    ACTION_SCHEMA,
    VARIANT_SCHEMA,
    Action,
    ActionParseError,
    parse_action,
)
from glidepilot.geometry import fit_within, snap_to_patch
from glidepilot.platform.base import EncodedImage
from glidepilot.prompts import correction_prompt

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_RETRY_DELAY = 60.0

T = TypeVar("T")


class ProviderError(RuntimeError):
    """The model could not be reached or refused. The message is shown to the user."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


class Transport(Protocol):
    def request(
        self, method: str, url: str, headers: dict[str, str], body: Any, timeout: float
    ) -> Any: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Following a redirect would resend the API key and screenshot to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def is_local_url(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class HttpTransport:
    def request(
        self, method: str, url: str, headers: dict[str, str], body: Any, timeout: float
    ) -> Any:
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ProviderError(
                f"The provider address must start with http:// or https://: {url}"
            )
        handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
        if is_local_url(url):
            handlers.append(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            url,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Content-Type": "application/json",
                "User-Agent": f"glidepilot/{__version__}",
                **headers,
            },
        )
        try:
            with urllib.request.build_opener(*handlers).open(
                request, timeout=timeout
            ) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            raise _http_error(error) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
            reason = getattr(error, "reason", None) or error
            host = urllib.parse.urlsplit(url).netloc
            raise ProviderError(f"Cannot reach {host}: {reason}", retryable=True) from error
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("The model server sent an unreasonably large reply.")
        try:
            return json.loads(raw)
        except ValueError as error:
            raise ProviderError("The model server did not reply with JSON.") from error


def _http_error(error: urllib.error.HTTPError) -> ProviderError:
    with error:
        text = error.read(65536).decode("utf-8", "replace")
    detail = text
    try:
        data = json.loads(text)
        if isinstance(data, list) and data:
            data = data[0]
        inner = data.get("error", data) if isinstance(data, dict) else data
        detail = inner.get("message", text) if isinstance(inner, dict) else str(inner)
    except (ValueError, AttributeError):
        pass
    hint = {
        401: "The API key was rejected. ",
        403: "Access was denied. ",
        429: "Rate limited. ",
    }
    retry_after = None
    with contextlib.suppress(ValueError):  # it may also be a date, which is ignored
        retry_after = float(error.headers.get("Retry-After", ""))
    return ProviderError(
        f"{hint.get(error.code, '')}HTTP {error.code}: {' '.join(str(detail).split())[:500]}",
        status=error.code,
        retryable=error.code in (408, 409, 429, 500, 502, 503, 504, 529),
        retry_after=retry_after,
    )


@dataclass
class Exchange:
    """Everything one model call needs. ``corrections`` holds (bad reply, error) pairs.

    ``image`` is ``None`` for text-only turns. ``schema`` is one flat object;
    ``variant_schema`` says the same with one object per action, for servers that turn it
    into a grammar.
    """

    system: str
    prompt: str
    image: EncodedImage | None
    corrections: list[tuple[str, str]]
    schema: dict[str, Any] = field(default_factory=lambda: ACTION_SCHEMA)
    variant_schema: dict[str, Any] = field(default_factory=lambda: VARIANT_SCHEMA)

    @property
    def image_base64(self) -> str:
        return base64.b64encode(self.image.data).decode("ascii") if self.image else ""

    def followups(self) -> list[tuple[str, str]]:
        """Alternating ("assistant" | "user", text) turns after the first user message."""
        turns = []
        for reply, error in self.corrections:
            turns.append(("assistant", reply or "(empty reply)"))
            turns.append(("user", correction_prompt(error)))
        return turns


class VisionProvider(ABC):
    name = ""
    default_coordinates = "normalized"
    vision = True  # False for models that only read text

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str = "",
        *,
        timeout: float = 120.0,
        coordinates: str = "auto",
        transport: Transport | None = None,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.transport: Transport = transport or HttpTransport()
        if coordinates == "auto":
            coordinates = self.default_coordinates
            compact = model.lower().replace("-", "").replace("_", "")
            if "qwen2.5vl" in compact or "qwen25vl" in compact:
                coordinates = "pixel"
        self.coordinates = coordinates

    @property
    def is_local(self) -> bool:
        return is_local_url(self.base_url)

    def image_size(self, width: int, height: int, max_side: int) -> tuple[int, int]:
        size = fit_within(width, height, max_side)
        return snap_to_patch(*size) if self.coordinates == "pixel" else size

    @abstractmethod
    def complete(self, exchange: Exchange) -> str:
        """Send one request and return the raw reply text."""

    @abstractmethod
    def check(self) -> str:
        """Verify server, key and model without sending a screenshot.

        Returns a short success message or raises ``ProviderError``.
        """

    def next_action(
        self,
        system: str,
        prompt: str,
        image: EncodedImage,
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_corrections: int = 2,
        max_retries: int = 3,
    ) -> Action:
        """Ask for one action, retrying network trouble and malformed replies."""
        pixel_size = (image.width, image.height) if self.coordinates == "pixel" else None
        return self.ask(
            Exchange(system, prompt, image, []),
            lambda reply: parse_action(reply, pixel_size),
            sleep=sleep,
            max_corrections=max_corrections,
            max_retries=max_retries,
        )

    def ask(
        self,
        exchange: Exchange,
        parse: Callable[[str], T],
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_corrections: int = 2,
        max_retries: int = 3,
    ) -> T:
        """Complete ``exchange`` and parse the reply.

        ``parse`` raises ``ActionParseError`` for a malformed reply. The model then sees
        the message and gets another try.
        """
        while True:
            reply = ""
            try:
                reply = self._complete_with_retry(exchange, sleep, max_retries)
                return parse(reply)
            except ActionParseError as error:
                if len(exchange.corrections) >= max_corrections:
                    raise ProviderError(
                        f"{self.model} did not return a usable action after "
                        f"{max_corrections + 1} attempts: {error}"
                    ) from error
                exchange.corrections.append((reply[:4000], str(error)))

    def _complete_with_retry(
        self, exchange: Exchange, sleep: Callable[[float], None], max_retries: int
    ) -> str:
        attempt = 0
        while True:
            try:
                return self.complete(exchange)
            except ProviderError as error:
                if not error.retryable or attempt >= max_retries:
                    raise
                delay = error.retry_after if error.retry_after is not None else 2.0**attempt
                if delay > MAX_RETRY_DELAY:
                    raise  # e.g. a used-up daily quota: waiting will not help
                sleep(max(delay, 0.0))
                attempt += 1

    def _post(self, path: str, headers: dict[str, str], body: Any) -> dict[str, Any]:
        return self._object(
            self.transport.request("POST", self.base_url + path, headers, body, self.timeout)
        )

    def _get(self, path: str, headers: dict[str, str]) -> dict[str, Any]:
        timeout = min(self.timeout, 10.0)
        return self._object(
            self.transport.request("GET", self.base_url + path, headers, None, timeout)
        )

    @staticmethod
    def _object(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ProviderError("The model server sent an unexpected reply.")
        return value
