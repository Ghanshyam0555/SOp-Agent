from __future__ import annotations

import time
from typing import TypeVar

from anthropic import Anthropic

from harness.llm.base import LLMError
from harness.trace import LLMCallRecord

T = TypeVar("T")


class AnthropicClient:
    provider = "anthropic"

    def __init__(
        self,
        api_key: str,
        extract_model: str,
        respond_model: str,
        timeout: int,
        workspace_id: str | None = None,
        thinking: str = "disabled",
    ) -> None:
        headers = {"anthropic-workspace-id": workspace_id} if workspace_id else None
        self._client = Anthropic(api_key=api_key, timeout=timeout, default_headers=headers)
        self._extract_model = extract_model
        self._respond_model = respond_model
        self._thinking = {"type": thinking} if thinking in {"disabled", "adaptive"} else None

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
            response = self._client.messages.parse(
                model=self._extract_model,
                max_tokens=1024,
                system=_cached_system(system),
                messages=messages,
                output_format=schema,
                **self._request_kwargs(timeout),
            )
            stop_reason = getattr(response, "stop_reason", None)
            parsed = response.parsed_output
            if stop_reason == "max_tokens" or parsed is None:
                record = _record(
                    role,
                    self._extract_model,
                    started,
                    response.usage,
                    False,
                    "max_tokens" if stop_reason == "max_tokens" else "empty",
                    stop_reason,
                )
                raise LLMError("anthropic extract returned no usable output", record)
            return parsed, _record(role, self._extract_model, started, response.usage, True, None, stop_reason)
        except LLMError:
            raise
        except Exception as exc:
            record = _record(role, self._extract_model, started, None, False, type(exc).__name__, None)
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
            response = self._client.messages.create(
                model=self._respond_model,
                max_tokens=max_tokens,
                system=_cached_system(system),
                messages=messages,
                **self._request_kwargs(timeout),
            )
            text_blocks = [block.text for block in response.content if getattr(block, "type", "") == "text"]
            text = "".join(text_blocks)
            stop_reason = getattr(response, "stop_reason", None)
            truncated = stop_reason == "max_tokens" and not any(block.strip() for block in text_blocks)
            return text, _record(
                role,
                self._respond_model,
                started,
                response.usage,
                not truncated,
                "responder_truncated" if truncated else None,
                stop_reason,
            )
        except Exception as exc:
            record = _record(role, self._respond_model, started, None, False, type(exc).__name__, None)
            raise LLMError(str(exc), record) from exc

    def _request_kwargs(self, timeout: float | None) -> dict[str, object]:
        kwargs: dict[str, object] = {}
        if self._thinking is not None:
            kwargs["thinking"] = self._thinking
        if timeout is not None:
            kwargs["timeout"] = timeout
        return kwargs


def _cached_system(text: str) -> list[dict[str, object]]:
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _record(
    role: str,
    model: str,
    started: float,
    usage: object,
    ok: bool,
    error: str | None,
    stop_reason: str | None,
) -> LLMCallRecord:
    return LLMCallRecord(
        role=role,  # type: ignore[arg-type]
        provider="anthropic",
        model=model,
        latency_ms=int((time.perf_counter() - started) * 1000),
        input_tokens=_usage_value(usage, "input_tokens"),
        output_tokens=_usage_value(usage, "output_tokens"),
        ok=ok,
        error=error,
        stop_reason=stop_reason,
    )


def _usage_value(usage: object, name: str) -> int | None:
    if usage is None:
        return None
    value = getattr(usage, name, None)
    if isinstance(value, int):
        return value
    return None
