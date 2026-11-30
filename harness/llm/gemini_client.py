from __future__ import annotations

import time
from typing import TypeVar

from google import genai
from google.genai import types

from harness.llm.base import LLMError
from harness.llm.retry import call_with_retries
from harness.trace import LLMCallRecord

T = TypeVar("T")


class GeminiClient:
    provider = "gemini"

    def __init__(
        self,
        api_key: str,
        extract_model: str,
        respond_model: str,
        timeout: int,
        min_interval: float = 0,
    ) -> None:
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout * 1000),
        )
        self._extract_model = extract_model
        self._respond_model = respond_model
        self._min_interval = min_interval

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
            response = self._generate(
                deadline=timeout,
                model=self._extract_model,
                contents=_contents(messages),
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_schema=schema,
                    http_options=_http_options(timeout),
                ),
            )
            parsed = response.parsed
            if parsed is None:
                raise RuntimeError("model returned no parsed output")
            if not isinstance(parsed, schema):
                parsed = schema.model_validate(parsed)
            return parsed, _record(role, self._extract_model, started, response, True, None)
        except Exception as exc:
            record = _record(role, self._extract_model, started, None, False, _error_label(exc))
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
        started = time.perf_counter()
        try:
            response = self._generate(
                deadline=timeout,
                model=self._respond_model,
                contents=_contents(messages),
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    max_output_tokens=max_tokens,
                    http_options=_http_options(timeout),
                ),
            )
            return response.text or "", _record(role, self._respond_model, started, response, True, None)
        except Exception as exc:
            record = _record(role, self._respond_model, started, None, False, _error_label(exc))
            raise LLMError(str(exc), record) from exc


    def _generate(self, *, deadline: float | None = None, **kwargs: object) -> object:
        return call_with_retries(
            lambda: self._client.models.generate_content(**kwargs),
            min_interval=self._min_interval,
            deadline=deadline,
        )


def _http_options(timeout: float | None) -> types.HttpOptions | None:
    if timeout is None:
        return None
    return types.HttpOptions(timeout=max(int(timeout * 1000), 1))


def _contents(messages: list[dict[str, str]]) -> list[dict[str, object]]:
    contents: list[dict[str, object]] = []
    for message in messages:
        role = "model" if message["role"] == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": message["content"]}]})
    if not contents:
        contents.append({"role": "user", "parts": [{"text": ""}]})
    return contents


def _error_label(exc: Exception) -> str:
    return "daily_quota" if "perday" in str(exc).lower() else type(exc).__name__


def _record(role: str, model: str, started: float, response: object, ok: bool, error: str | None) -> LLMCallRecord:
    usage = getattr(response, "usage_metadata", None) if response is not None else None
    return LLMCallRecord(
        role=role,  # type: ignore[arg-type]
        provider="gemini",
        model=model,
        latency_ms=int((time.perf_counter() - started) * 1000),
        input_tokens=_int_attr(usage, "prompt_token_count"),
        output_tokens=_int_attr(usage, "candidates_token_count"),
        ok=ok,
        error=error,
    )


def _int_attr(obj: object, name: str) -> int | None:
    if obj is None:
        return None
    value = getattr(obj, name, None)
    if isinstance(value, int):
        return value
    return None
