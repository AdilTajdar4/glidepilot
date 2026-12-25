"""Any server with an OpenAI-style /chat/completions endpoint."""

from __future__ import annotations

import re
from typing import Any

from glidepilot.actions import ActionParseError
from glidepilot.providers.base import Exchange, ProviderError, Transport, VisionProvider

_FORMAT_PROBLEM = re.compile(
    r"response_format|json_schema|json_object|json mode|structured|schema|grammar"
    r"|no endpoints found",
    re.IGNORECASE,
)
_NEXT_FORMAT = {"json_schema": "json_object", "json_object": "text"}


class OpenAICompatibleProvider(VisionProvider):
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str = "",
        *,
        name: str = "custom",
        response_format: str = "json_schema",
        key_required: bool = False,
        per_action_schema: bool = False,
        vision: bool = True,
        timeout: float = 120.0,
        coordinates: str = "auto",
        transport: Transport | None = None,
    ) -> None:
        super().__init__(
            model,
            base_url,
            api_key,
            timeout=timeout,
            coordinates=coordinates,
            transport=transport,
        )
        self.name = name
        self._format = response_format
        self._key_required = key_required
        self._per_action_schema = per_action_schema
        self.vision = vision

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _response_format(self, exchange: Exchange) -> dict[str, Any]:
        if self._format == "json_schema":
            shape = exchange.variant_schema if self._per_action_schema else exchange.schema
            schema = {"name": "desktop_action", "schema": shape}
            return {"response_format": {"type": "json_schema", "json_schema": schema}}
        if self._format == "json_object":
            return {"response_format": {"type": "json_object"}}
        return {}

    def plan(self, task: str) -> str:
        """Request instructions without screen or desktop access."""
        body = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "Give a concise numbered Windows plan in the user's language, under 100 words. You cannot see or control the computer.",
                },
                {"role": "user", "content": task},
            ],
        }
        return self._read(self._post("/chat/completions", self._headers(), body))

    def complete(self, exchange: Exchange) -> str:
        content: str | list[dict[str, Any]] = exchange.prompt
        if exchange.image:
            url = f"data:{exchange.image.mime};base64,{exchange.image_base64}"
            content = [
                {"type": "text", "text": exchange.prompt},
                {"type": "image_url", "image_url": {"url": url}},
            ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": exchange.system},
            {"role": "user", "content": content},
        ]
        messages += [{"role": role, "content": text} for role, text in exchange.followups()]
        while True:
            body = {
                "model": self.model,
                "messages": messages,
                **self._response_format(exchange),
            }
            try:
                data = self._post("/chat/completions", self._headers(), body)
                break
            except ProviderError as error:
                # Servers differ in which JSON modes they know. Step down and remember.
                unsupported = error.status in (400, 404, 422) and _FORMAT_PROBLEM.search(
                    str(error)
                )
                if not unsupported or self._format not in _NEXT_FORMAT:
                    raise
                self._format = _NEXT_FORMAT[self._format]
        return self._read(data)

    def _read(self, data: dict[str, Any]) -> str:
        if data.get("error"):  # OpenRouter reports upstream failures with HTTP 200
            error = data["error"]
            message = error.get("message") if isinstance(error, dict) else error
            code = error.get("code") if isinstance(error, dict) else None
            raise ProviderError(f"{self.name}: {message}", retryable=code in (429, 502, 503))
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError(f"{self.name} sent a reply without choices.")
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise ProviderError(f"{self.name} sent a reply without a message.")
        if message.get("refusal"):
            raise ProviderError(f"The model declined: {message['refusal']}")
        if choices[0].get("finish_reason") == "length":
            raise ActionParseError("the reply was cut off; keep it much shorter")
        content = message.get("content")
        if isinstance(content, list):
            texts = [p.get("text") for p in content if isinstance(p, dict)]
            return "".join(t for t in texts if isinstance(t, str))
        return content if isinstance(content, str) else ""

    def check(self) -> str:
        if self._key_required and not self.api_key:
            raise ProviderError(f"No API key for {self.name}.")
        data = self._get("/models", self._headers())
        entries = data.get("data")
        ids = (
            {m.get("id") for m in entries if isinstance(m, dict)}
            if isinstance(entries, list)
            else set()
        )
        if ids and self.model not in ids:
            raise ProviderError(
                f"{self.name} is reachable but does not list the model {self.model}"
            )
        return (
            f"{self.name} is reachable and lists {self.model}"
            if ids
            else f"{self.name} is reachable"
        )
