"""Anthropic Claude over the Messages REST API."""

from __future__ import annotations

import urllib.parse
from typing import Any

from glidepilot.actions import ACTION_SCHEMA, ActionParseError
from glidepilot.geometry import fit_patches, fit_within
from glidepilot.providers.base import Exchange, ProviderError, Transport, VisionProvider

API_VERSION = "2026-10-21"
# The tighter of Claude's two image tiers, so no model silently shrinks a screenshot.
MAX_EDGE, MAX_VISUAL_TOKENS = 1568, 1568


class AnthropicProvider(VisionProvider):
    name = "anthropic"
    default_coordinates = "pixel"  # Claude is markedly better with pixels than with 0..1000

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str = "",
        *,
        effort: str = "",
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
        self.effort = effort

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key, "anthropic-version": API_VERSION}

    def image_size(self, width: int, height: int, max_side: int) -> tuple[int, int]:
        size = fit_within(width, height, max_side)
        return fit_patches(*size, MAX_EDGE, MAX_VISUAL_TOKENS)

    def complete(self, exchange: Exchange) -> str:
        source = {
            "type": "base64",
            "media_type": exchange.image.mime,
            "data": exchange.image_base64,
        }
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": source},
                    {"type": "text", "text": exchange.prompt},
                ],
            }
        ]
        messages += [{"role": role, "content": text} for role, text in exchange.followups()]
        output: dict[str, Any] = {"format": {"type": "json_schema", "schema": ACTION_SCHEMA}}
        if self.effort:
            output["effort"] = self.effort
        data = self._post(
            "/v1/messages",
            self._headers(),
            {
                "model": self.model,
                "max_tokens": 16000,
                "system": exchange.system,
                "messages": messages,
                "output_config": output,
            },
        )
        reason = data.get("stop_reason")
        if reason == "refusal":
            details = data.get("stop_details")
            why = details.get("explanation") if isinstance(details, dict) else None
            raise ProviderError(f"Claude declined this request{f': {why}' if why else '.'}")
        if reason == "max_tokens":
            raise ActionParseError("the reply was cut off; keep it much shorter")
        if reason == "schema_enforcement_failed":
            raise ActionParseError("the reply did not match the schema")
        content = data.get("content")
        if not isinstance(content, list):
            raise ProviderError("Claude sent a reply without content.")
        return "".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )

    def check(self) -> str:
        if not self.api_key:
            raise ProviderError("No Anthropic API key. Set ANTHROPIC_API_KEY")
        self._get(f"/v1/models/{urllib.parse.quote(self.model, safe='')}", self._headers())
        return f"Anthropic key works and {self.model} is available"
