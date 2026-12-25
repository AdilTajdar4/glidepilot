"""Google Gemini over REST. Several Flash models have a free tier."""

from __future__ import annotations

import urllib.parse
from typing import Any

from glidepilot.actions import ACTION_SCHEMA, ActionParseError
from glidepilot.providers.base import Exchange, ProviderError, VisionProvider


class GeminiProvider(VisionProvider):
    name = "gemini"

    def _headers(self) -> dict[str, str]:
        # In a header, not the query string, so the key cannot end up in URL logs.
        return {"x-goog-api-key": self.api_key}

    def _model_path(self) -> str:
        return (
            f"/v1beta/models/{urllib.parse.quote(self.model.removeprefix('models/'), safe='')}"
        )

    def complete(self, exchange: Exchange) -> str:
        contents: list[dict[str, Any]] = [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": exchange.image.mime,
                            "data": exchange.image_base64,
                        }
                    },
                    {"text": exchange.prompt},
                ],
            }
        ]
        contents += [
            {"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]}
            for role, text in exchange.followups()
        ]
        data = self._post(
            f"{self._model_path()}:generateContent",
            self._headers(),
            {
                "systemInstruction": {"parts": [{"text": exchange.system}]},
                "contents": contents,
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseJsonSchema": ACTION_SCHEMA,
                },
            },
        )
        feedback = data.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise ProviderError(f"Gemini declined this request ({feedback['blockReason']}).")
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or not candidates
            or not isinstance(candidates[0], dict)
        ):
            raise ProviderError("Gemini sent a reply without candidates.")
        candidate = candidates[0]
        reason = candidate.get("finishReason", "STOP")
        if reason == "MAX_TOKENS":
            raise ActionParseError("the reply was cut off; keep it much shorter")
        if reason in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
            raise ProviderError(f"Gemini declined this request ({reason}).")
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        return "".join(
            p["text"]
            for p in parts or []
            if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
        )

    def check(self) -> str:
        if not self.api_key:
            raise ProviderError(
                "No Gemini API key. Create a free one at https://aistudio.google.com/apikey "
                "and set GEMINI_API_KEY"
            )
        self._get(self._model_path(), self._headers())
        return f"Gemini key works and {self.model} is available"
