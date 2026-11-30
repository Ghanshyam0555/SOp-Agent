import time

import pytest

from apps.insurance_claims.agent import InsuranceAgent
from apps.insurance_claims.data import load_fixture_data
from harness.config import Settings
from harness.llm.base import LLMError
from harness.llm.fake import FakeLLM
from harness.llm.retry import call_with_retries
from harness.trace import LLMCallRecord


def test_two_rate_limits_wait_at_most_two_seconds() -> None:
    calls = {"n": 0}

    def call() -> object:
        calls["n"] += 1
        raise RuntimeError("429 resource exhausted, retry in 30s")

    slept: list[float] = []
    with pytest.raises(RuntimeError, match="429"):
        call_with_retries(call, min_interval=0, sleep=slept.append)
    assert calls["n"] == 2
    assert slept == [2.0]


def test_retry_sleep_stays_inside_the_remaining_deadline() -> None:
    calls = {"n": 0}

    def call() -> object:
        calls["n"] += 1
        raise RuntimeError("429 resource exhausted, retry in 14s")

    clock = {"t": 0.0}
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["t"] += seconds

    with pytest.raises(RuntimeError, match="429"):
        call_with_retries(call, min_interval=4.5, sleep=sleep, now=lambda: clock["t"], deadline=15)
    assert sum(slept) <= 15
    assert calls["n"] < 6


def test_a_daily_quota_error_is_not_retried() -> None:
    calls = {"n": 0}

    def call() -> object:
        calls["n"] += 1
        raise RuntimeError("429 RESOURCE_EXHAUSTED {'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier'}")

    slept: list[float] = []
    with pytest.raises(RuntimeError, match="PerDay"):
        call_with_retries(call, min_interval=4.5, sleep=slept.append)
    assert calls["n"] == 1


def test_rate_limited_turn_uses_the_template_inside_the_deadline() -> None:
    class Limited(FakeLLM):
        def extract(self, **kwargs: object) -> tuple[object, LLMCallRecord]:
            raise LLMError(
                "429 resource exhausted",
                LLMCallRecord(role="extract", provider="fake", model="fake", latency_ms=1, ok=False, error="429"),
            )

    settings = Settings(consent_poll_interval_seconds=0, turn_deadline_seconds=15)
    agent = InsuranceAgent(load_fixture_data(), settings)
    session, _greeting = agent.new_session(Limited(), "default")
    started = time.perf_counter()
    result = agent.handle_turn(session, "My name is Margaret Chen")
    elapsed = time.perf_counter() - started
    assert elapsed < settings.turn_deadline_seconds
    assert "rephrase" in result.reply.lower()
    assert result.trace.extraction_failed is True
    assert result.trace.deadline_hit is False


def test_a_turn_past_the_deadline_does_not_call_the_model() -> None:
    class Exploding(FakeLLM):
        def extract(self, **kwargs: object) -> tuple[object, LLMCallRecord]:
            raise AssertionError("extract should not run")

        def generate(self, **kwargs: object) -> tuple[str, LLMCallRecord]:
            raise AssertionError("respond should not run")

    settings = Settings(consent_poll_interval_seconds=0, turn_deadline_seconds=0)
    agent = InsuranceAgent(load_fixture_data(), settings)
    session, _greeting = agent.new_session(Exploding(), "default")
    result = agent.handle_turn(session, "My name is Margaret Chen")
    assert result.trace.deadline_hit is True
    assert "rephrase" in result.reply.lower()
