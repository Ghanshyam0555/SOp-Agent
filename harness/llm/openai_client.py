from __future__ import annotations

import time
from typing import TypeVar

from openai import OpenAI

from harness.llm.base import LLMError
from harness.trace import LLMCallRecord

T = TypeVar("T")


class OpenAIClient:
    provider = "openai"

    def __init__(self, api_key: str, extract_model: str, respond_model: str, timeout: int) -> None:
        self._client = OpenAI(api_key=api_key, timeout=timeout)
        self._extract_model = extract_model
        self._respond_model = respond_model

    def extract(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        schema: type[T],
        role: str = "extract",
        timeout: float | None = None,
    ) -> tuple[T, LLMCallRecord]:
        started = time.perf_counter()
        try:
            response = self._client.responses.parse(
                model=self._extract_model,
                input=[{"role": "system", "content": system}, *messages],
                text_format=schema,
                **_timeout(timeout),
            )
            parsed = response.output_parsed
            if parsed is None:
                raise RuntimeError("model returned no parsed output")
            return parsed, _record(role, self.provider, self._extract_model, started, response.usage, True, None)
        except Exception as exc:
            record = _record(role, self.provider, self._extract_model, started, None, False, type(exc).__name__)
            raise LLMError(str(exc), record) from exc

    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        role: str = "respond",
        max_tokens: int = 400,
        timeout: float | None = None,
    ) -> tuple[str, LLMCallRecord]:
        del max_tokens
        started = time.perf_counter()
        try:
            response = self._client.responses.create(
                model=self._respond_model,
                input=[{"role": "system", "content": system}, *messages],
                **_timeout(timeout),
            )
            text = response.output_text or ""
            return text, _record(role, self.provider, self._respond_model, started, response.usage, True, None)
        except Exception as exc:
            record = _record(role, self.provider, self._respond_model, started, None, False, type(exc).__name__)
            raise LLMError(str(exc), record) from exc


def _record(role: str, provider: str, model: str, started: float, usage: object, ok: bool, error: str | None) -> LLMCallRecord:
    return LLMCallRecord(
        role=role,  # type: ignore[arg-type]
        provider=provider,
        model=model,
        latency_ms=_latency(started),
        input_tokens=_usage_value(usage, "input_tokens"),
        output_tokens=_usage_value(usage, "output_tokens"),
        ok=ok,
        error=error,
    )


def _usage_value(usage: object, name: str) -> int | None:
    if usage is None:
        return None
    value = getattr(usage, name, None)
    if isinstance(value, int):
        return value
    return None


def _timeout(timeout: float | None) -> dict[str, float]:
    if timeout is None:
        return {}
    return {"timeout": timeout}


def _latency(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
