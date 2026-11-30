from __future__ import annotations

import hashlib
import os
import threading
from typing import Protocol

from harness.trace import TurnTrace


class _Span:
    def set_attribute(self, key: str, value: object) -> None:
        del key, value

    def __enter__(self) -> _Span:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Tracer(Protocol):
    def start_as_current_span(self, name: str) -> _Span: ...


class _NoopTracer:
    def start_as_current_span(self, name: str) -> _Span:
        del name
        return _Span()


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.turns_total = 0
        self.turn_latency_ms: list[int] = []
        self.llm_calls_total: dict[str, int] = {}
        self.llm_latency_ms: dict[str, list[int]] = {}
        self.extraction_failed_total = 0
        self.template_fallback_total: dict[str, int] = {}
        self.guard_triggered_total = 0
        self.verification_outcome_total: dict[str, int] = {}
        self.handoff_total: dict[str, int] = {}
        self.off_topic_total = 0
        self.deadline_hit_total = 0
        self.tool_blocked_total: dict[str, int] = {}

    def record_turn(self, trace: TurnTrace) -> None:
        with self._lock:
            self.turns_total += 1
            self.turn_latency_ms.append(trace.latency_ms)
            if trace.extraction_failed:
                self.extraction_failed_total += 1
                self.template_fallback_total["extraction_failed"] = (
                    self.template_fallback_total.get("extraction_failed", 0) + 1
                )
            if trace.guard_triggered:
                self.guard_triggered_total += 1
            if trace.deadline_hit:
                self.deadline_hit_total += 1
                self.template_fallback_total["deadline"] = self.template_fallback_total.get("deadline", 0) + 1
            if not any(call.role == "respond" for call in trace.llm_calls) and not trace.extraction_failed:
                self.template_fallback_total["canned_or_template"] = (
                    self.template_fallback_total.get("canned_or_template", 0) + 1
                )
            for call in trace.llm_calls:
                key = f"{call.provider}|{call.role}|{call.ok}"
                self.llm_calls_total[key] = self.llm_calls_total.get(key, 0) + 1
                self.llm_latency_ms.setdefault(call.role, []).append(call.latency_ms)
            for tool in trace.tool_calls:
                if tool.blocked:
                    self.tool_blocked_total[tool.name] = self.tool_blocked_total.get(tool.name, 0) + 1
            if trace.phase_after == "HANDOFF":
                self.handoff_total["handoff"] = self.handoff_total.get("handoff", 0) + 1
            if "off_topic" in trace.decision.get("reasons", []):
                self.off_topic_total += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "turns_total": self.turns_total,
                "turn_latency_ms": _stats(self.turn_latency_ms),
                "llm_calls_total": dict(self.llm_calls_total),
                "llm_latency_ms": {role: _stats(values) for role, values in self.llm_latency_ms.items()},
                "extraction_failed_total": self.extraction_failed_total,
                "template_fallback_total": dict(self.template_fallback_total),
                "guard_triggered_total": self.guard_triggered_total,
                "verification_outcome_total": dict(self.verification_outcome_total),
                "handoff_total": dict(self.handoff_total),
                "off_topic_total": self.off_topic_total,
                "deadline_hit_total": self.deadline_hit_total,
                "tool_blocked_total": dict(self.tool_blocked_total),
            }


def prompt_fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def session_hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]


def tracer() -> _NoopTracer:
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return _NoopTracer()
    try:
        from opentelemetry import trace
    except ImportError:
        return _NoopTracer()
    return trace.get_tracer("sop")  # type: ignore[return-value]


METRICS = Metrics()


def _stats(values: list[int]) -> dict[str, float]:
    if not values:
        return {"p50": 0, "p95": 0}
    ordered = sorted(values)
    return {"p50": float(ordered[_index(ordered, 50)]), "p95": float(ordered[_index(ordered, 95)])}


def _index(ordered: list[int], pct: int) -> int:
    return min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
