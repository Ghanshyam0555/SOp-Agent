from __future__ import annotations

from harness.config import Settings
from harness.llm.anthropic_client import AnthropicClient
from harness.llm.base import LLMClient
from harness.llm.fake import FakeLLM
from harness.llm.gemini_client import GeminiClient
from harness.llm.openai_client import OpenAIClient


def build_llm(
    settings: Settings,
    api_key_override: str | None = None,
    provider_override: str | None = None,
) -> LLMClient:
    requested = (provider_override or settings.llm_provider).lower()
    if requested == "fake":
        if not settings.allow_fake_provider:
            raise ValueError("fake provider is disabled")
        return FakeLLM()
    provider = _resolve_auto(settings) if requested == "auto" else requested
    key = _key_for(settings, provider, api_key_override)
    if key is None:
        raise ValueError(f"no API key for provider {provider}")
    if provider == "openai":
        return OpenAIClient(key, settings.openai_extract_model, settings.openai_respond_model, settings.llm_timeout_seconds)
    if provider == "anthropic":
        return AnthropicClient(
            key,
            settings.anthropic_extract_model,
            settings.anthropic_respond_model,
            settings.llm_timeout_seconds,
            settings.anthropic_workspace_id,
            settings.anthropic_thinking,
        )
    if provider == "gemini":
        return GeminiClient(
            key,
            settings.gemini_extract_model,
            settings.gemini_respond_model,
            settings.llm_timeout_seconds,
            settings.llm_min_interval_seconds,
        )
    raise ValueError(f"unknown provider {provider}")


def _resolve_auto(settings: Settings) -> str:
    if settings.openai_api_key:
        return "openai"
    if settings.anthropic_api_key:
        return "anthropic"
    if settings.gemini_api_key:
        return "gemini"
    raise ValueError("no API key is configured")


def _key_for(settings: Settings, provider: str, override: str | None) -> str | None:
    if override:
        return override
    if provider == "openai":
        return settings.openai_api_key
    if provider == "anthropic":
        return settings.anthropic_api_key
    if provider == "gemini":
        return settings.gemini_api_key
    return None
