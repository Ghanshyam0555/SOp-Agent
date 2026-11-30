from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["extract", "respond", "simulate", "judge"]


class LLMCallRecord(BaseModel):
    role: Role
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    ok: bool
    error: str | None = None
    stop_reason: str | None = None


class ToolCallRecord(BaseModel):
    name: str
    args: dict[str, object] = Field(default_factory=dict)
    ok: bool
    result_summary: str
    blocked: bool = False


class TurnTrace(BaseModel):
    turn: int
    phase_before: str
    phase_after: str
    awaiting_before: str
    extraction: dict[str, object] = Field(default_factory=dict)
    extraction_failed: bool = False
    decision: dict[str, object] = Field(default_factory=dict)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    response_action: str = ""
    guard_triggered: bool = False
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
    allowed_facts: list[str] = Field(default_factory=list)
    latency_ms: int = 0
    extract_ms: int = 0
    policy_ms: int = 0
    respond_ms: int = 0
    guard_ms: int = 0
    total_ms: int = 0
    extraction_path: str = "llm"
    responder_truncated: bool = False
    deadline_hit: bool = False
    policy_number_unparsed: bool = False
    prompt_sha: str = ""


def mask_name(value: str) -> str:
    parts = [part for part in value.split() if part]
    return " ".join(part[0] + ("*" * (len(part) - 1)) for part in parts)


def mask_email(value: str) -> str:
    local, separator, domain = value.partition("@")
    if separator == "" or local == "":
        return "***"
    return local[0] + ("*" * (len(local) - 1)) + "@" + domain


def mask_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if digits == "":
        return ""
    if len(digits) <= 4:
        return "*" * len(digits)
    return ("*" * (len(digits) - 4)) + digits[-4:]


def mask_dob(value: date) -> str:
    return f"****-**-{value.day:02d}"


def mask_last4(value: str) -> str:
    del value
    return "****"


def mask_secret(value: str | None) -> str:
    if not value:
        return ""
    return "***"
