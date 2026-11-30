from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel

from harness.trace import LLMCallRecord

T = TypeVar("T")

MARKER = "<<LLM_REPLY>>"


class FakeLLM:
    provider = "fake"

    def __init__(
        self,
        extractions: list[BaseModel] | Callable[[list[dict[str, str]]], BaseModel] | None = None,
        reply_fn: Callable[[str, list[dict[str, str]]], str] | None = None,
    ) -> None:
        self._extractions = extractions
        self._reply_fn = reply_fn
        self._index = 0

    def extract(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        schema: type[T],
        role: str = "extract",
        timeout: float | None = None,
    ) -> tuple[T, LLMCallRecord]:
        del timeout
        del system
        value: BaseModel
        if callable(self._extractions):
            value = self._extractions(messages)
        elif self._extractions:
            value = self._extractions[min(self._index, len(self._extractions) - 1)]
            self._index += 1
        elif hasattr(schema, "empty"):
            value = schema.empty()
        else:
            raise RuntimeError("FakeLLM has no scripted extraction")
        if isinstance(value, dict):
            value = schema.model_validate(value)
        parsed = value if isinstance(value, schema) else schema.model_validate(value.model_dump())
        return parsed, _record(role, True, None)

    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        role: str = "respond",
        max_tokens: int = 400,
        timeout: float | None = None,
    ) -> tuple[str, LLMCallRecord]:
        del max_tokens, timeout
        text = self._reply_fn(system, messages) if self._reply_fn is not None else MARKER
        return text, _record(role, True, None)


def _record(role: str, ok: bool, error: str | None) -> LLMCallRecord:
    return LLMCallRecord(
        role=role,  # type: ignore[arg-type]
        provider="fake",
        model="fake",
        latency_ms=0,
        input_tokens=None,
        output_tokens=None,
        ok=ok,
        error=error,
    )
