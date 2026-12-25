"""Provider presets and the factory that turns settings into a ``VisionProvider``."""

from __future__ import annotations

import os
from dataclasses import dataclass

from glidepilot.config import Config, ConfigError
from glidepilot.providers.anthropic import AnthropicProvider
from glidepilot.providers.base import ProviderError, Transport, VisionProvider
from glidepilot.providers.gemini import GeminiProvider
from glidepilot.providers.ollama import OllamaProvider
from glidepilot.providers.openai_compat import OpenAICompatibleProvider

__all__ = [
    "PRESETS",
    "Preset",
    "ProviderError",
    "VisionProvider",
    "create_provider",
    "find_key",
]


@dataclass(frozen=True)
class Preset:
    name: str
    base_url: str
    model: str
    cost: str
    key_env: str = ""
    key_required: bool = True
    response_format: str = "json_schema"
    vision: bool = True


# Model names were checked against each provider's documentation in December 2026.
# They change often; any of them can be overridden with --model.
PRESETS = {
    p.name: p
    for p in (
        Preset("ollama", "http://localhost:11434", "qwen2.5vl", "Free, runs on your computer",
               "OLLAMA_API_KEY", key_required=False),
        Preset("gemini", "https://generativelanguage.googleapis.com", "gemini-3.8-flash",
               "Free tier (Google may use free-tier data for training)", "GEMINI_API_KEY"),
        Preset("openrouter", "https://openrouter.ai/api/v1", "google/gemma-4-31b-it:free",
               "Free models available (names end in :free)", "OPENROUTER_API_KEY"),
        Preset("groq", "https://api.groq.com/openai/v1", "qwen/qwen3.8-27b",
               "Free tier with limits, paid plans available", "GROQ_API_KEY", response_format="json_object"),
        Preset("lmstudio", "http://localhost:1234/v1", "",
               "Free, runs on your computer", key_required=False),
        Preset("vllm", "http://localhost:8000/v1", "",
               "Free, runs on your hardware", "VLLM_API_KEY", key_required=False),
        Preset("openai", "https://api.openai.com/v1", "gpt-6.1-terra", "Pay per use",
               "OPENAI_API_KEY"),
        Preset("deepseek", "https://api.deepseek.com/v1", "deepseek-flash", "Pay per use",
               "DEEPSEEK_API_KEY", response_format="json_object", vision=False),
        Preset("anthropic", "https://api.anthropic.com", "claude-opus-5-6", "Pay per use",
               "ANTHROPIC_API_KEY"),
        Preset("custom", "", "", "Any OpenAI-compatible server", "GLIDEPILOT_API_KEY",
               key_required=False),
    )
}  # fmt: skip


def find_key(preset: Preset, config: Config) -> tuple[str, str]:
    """Return (key, where it came from); the environment wins over the config file."""
    value = os.environ.get(preset.key_env, "").strip() if preset.key_env else ""
    if value:
        return value, preset.key_env
    stored = config.api_keys.get(preset.name, "").strip()
    return (stored, "config file") if stored else ("", "")


def create_provider(config: Config, transport: Transport | None = None) -> VisionProvider:
    preset = PRESETS.get(config.provider)
    if preset is None:
        raise ConfigError(
            f"unknown provider {config.provider!r}; choose one of {', '.join(PRESETS)}"
        )
    model = config.model or preset.model
    base_url = config.base_url or preset.base_url
    if not base_url:
        raise ConfigError(f"provider {preset.name} needs --base-url")
    if not model:
        raise ConfigError(f"provider {preset.name} needs --model")
    key, _ = find_key(preset, config)
    if preset.name == "ollama":
        return OllamaProvider(
            model, base_url, key,
            timeout=config.timeout, coordinates=config.coordinates, transport=transport,
        )  # fmt: skip
    if preset.name == "gemini":
        return GeminiProvider(
            model, base_url, key,
            timeout=config.timeout, coordinates=config.coordinates, transport=transport,
        )  # fmt: skip
    if preset.name == "anthropic":
        return AnthropicProvider(
            model, base_url, key, effort=config.effort,
            timeout=config.timeout, coordinates=config.coordinates, transport=transport,
        )  # fmt: skip
    return OpenAICompatibleProvider(
        model, base_url, key, name=preset.name, response_format=preset.response_format,
        key_required=preset.key_required,
        per_action_schema=preset.name in ("lmstudio", "vllm"), vision=preset.vision,
        timeout=config.timeout, coordinates=config.coordinates, transport=transport,
    )  # fmt: skip
