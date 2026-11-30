from __future__ import annotations

from typing import Protocol, TypeVar

from harness.trace import LLMCallRecord

T = TypeVar("T")


class LLMError(Exception):
    def __init__(self, message: str, record: LLMCallRecord) -> None:
        super().__init__(message)
        self.record = record


def is_auth_failure(message: str) -> bool:
    lowered = message.lower()
    if "429" in lowered or "resource_exhausted" in lowered or "quota" in lowered:
        return False
    if any(marker in lowered for marker in ("api key", "api_key", "invalid_api_key", "incorrect api key", "unauthenticated", "permission denied")):
        return True
    return any(token in lowered for token in ("code': 401", 'code": 401', "code': 403", 'code": 403', "status: 401", "status: 403"))


class LLMClient(Protocol):
    provider: str

    def extract(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        schema: type[T],
        role: str = "extract",
        timeout: float | None = None,
    ) -> tuple[T, LLMCallRecord]: ...

    def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        role: str = "respond",
        max_tokens: int = 400,
        timeout: float | None = None,
    ) -> tuple[str, LLMCallRecord]: ...
