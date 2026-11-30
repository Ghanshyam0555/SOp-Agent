from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from apps.insurance_claims.data import ConsentScenarioSpec


class ConsentResult(BaseModel):
    status: Literal["approved", "timeout"]
    polls: int


class ConsentService:
    def __init__(
        self,
        scenarios: dict[str, ConsentScenarioSpec],
        scenario: str,
        poll_interval: float,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        if scenario not in scenarios:
            raise ValueError(f"unknown consent scenario: {scenario}")
        self._sequence = list(scenarios[scenario].status_sequence)
        self._poll_interval = poll_interval
        self._sleeper = time.sleep if sleeper is None else sleeper

    def request(self, party_id: str) -> ConsentResult:
        del party_id
        polls = 0
        for index, status in enumerate(self._sequence):
            polls += 1
            if status == "approved":
                return ConsentResult(status="approved", polls=polls)
            has_another = index < len(self._sequence) - 1
            if has_another and self._poll_interval > 0 and self._sleeper is not None:
                self._sleeper(self._poll_interval)
        return ConsentResult(status="timeout", polls=polls)
