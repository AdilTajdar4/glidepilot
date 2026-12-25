"""Ollama: free, local and private. https://ollama.com"""

from __future__ import annotations

from typing import Any

from glidepilot.actions import ActionParseError
from glidepilot.providers.base import Exchange, ProviderError, VisionProvider


class OllamaProvider(VisionProvider):
    name = "ollama"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def complete(self, exchange: Exchange) -> str:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": exchange.system},
            {"role": "user", "content": exchange.prompt},
        ]
        if exchange.image:
            messages[1]["images"] = [exchange.image_base64]
        messages += [{"role": role, "content": text} for role, text in exchange.followups()]
        data = self._post(
            "/api/chat",
            self._headers(),
            {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "format": exchange.variant_schema,
                "think": False,  # long reasoning makes each step take minutes on a CPU
                "keep_alive": "15m",
                # The default context can be too small for a screenshot plus instructions,
                # and Ollama then cuts the instructions off without an error.
                "options": {"num_ctx": 8192, "num_predict": 2048, "temperature": 0},
            },
        )
        if data.get("error"):
            raise ProviderError(f"Ollama: {data['error']}")
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ProviderError("Ollama sent a reply without a message.")
        if data.get("done_reason") == "length":
            raise ActionParseError("the reply was cut off; keep it much shorter")
        return content

    def check(self) -> str:
        try:
            data = self._get("/api/tags", self._headers())
        except ProviderError as error:
            raise ProviderError(
                f"{error}. Is Ollama running? Get it free at https://ollama.com/download"
            ) from error
        entries = [m for m in data.get("models") or [] if isinstance(m, dict)]
        names = {str(m.get("name")): m for m in entries}
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if wanted not in names:
            raise ProviderError(
                f"Ollama is running but lacks the model. Run: ollama pull {self.model}"
            )
        shown = self._post("/api/show", self._headers(), {"model": self.model})
        capabilities = shown.get("capabilities")
        if isinstance(capabilities, list) and "vision" not in capabilities:
            raise ProviderError(f"{self.model} cannot see images. Try: ollama pull qwen2.5vl")
        return f"Ollama is running and {self.model} is ready"
