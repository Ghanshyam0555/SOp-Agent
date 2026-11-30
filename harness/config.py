from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

LlmProvider = Literal["openai", "anthropic", "gemini", "fake", "auto"]
ConsentScenario = Literal["default", "timeout"]

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class Settings(BaseModel):
    llm_provider: LlmProvider = "auto"
    openai_api_key: str | None = Field(default=None, repr=False)
    anthropic_api_key: str | None = Field(default=None, repr=False)
    openai_extract_model: str = "gpt-6-luna"
    openai_respond_model: str = "gpt-6-luna"
    anthropic_extract_model: str = "claude-haiku-5-5"
    anthropic_respond_model: str = "claude-haiku-5-5"
    anthropic_workspace_id: str | None = None
    anthropic_thinking: Literal["disabled", "adaptive", "omit"] = "disabled"
    gemini_api_key: str | None = Field(default=None, repr=False)
    gemini_extract_model: str = "gemini-3.5-flash-lite"
    gemini_respond_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: int = 20
    llm_min_interval_seconds: float = 0
    turn_deadline_seconds: float = 15
    allow_fake_provider: bool = False
    sop_today: date | None = None
    consent_scenario: ConsentScenario = "default"
    consent_poll_interval_seconds: float = 1.0
    max_verification_attempts: int = 3
    off_topic_human_threshold: int = 3
    session_ttl_minutes: int = 60
    allow_ui_api_key: bool = True
    canned_strict_replies: bool = True
    session_token_budget: int = 60000
    trace_dir: str | None = None

    @property
    def today(self) -> date:
        if self.sop_today is None:
            return date.today()
        return self.sop_today

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = _with_local_files(os.environ) if environ is None else environ
        return cls(
            llm_provider=_provider(env.get("LLM_PROVIDER")),
            openai_api_key=_optional_str(env.get("OPENAI_API_KEY")),
            anthropic_api_key=_first(env, "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "claude_api_key"),
            openai_extract_model=_str_or(env.get("OPENAI_EXTRACT_MODEL"), "gpt-6-luna"),
            openai_respond_model=_str_or(env.get("OPENAI_RESPOND_MODEL"), "gpt-6-luna"),
            anthropic_extract_model=_str_or(env.get("ANTHROPIC_EXTRACT_MODEL"), "claude-haiku-5-5"),
            anthropic_respond_model=_str_or(env.get("ANTHROPIC_RESPOND_MODEL"), "claude-haiku-5-5"),
            anthropic_workspace_id=_first(env, "ANTHROPIC_WORKSPACE_ID", "anthropic_workspace_id"),
            anthropic_thinking=_thinking(env.get("ANTHROPIC_THINKING")),
            gemini_api_key=_first(env, "GEMINI_API_KEY", "gemini_api_key"),
            gemini_extract_model=_str_or(env.get("GEMINI_EXTRACT_MODEL"), "gemini-3.5-flash-lite"),
            gemini_respond_model=_str_or(env.get("GEMINI_RESPOND_MODEL"), "gemini-3.5-flash-lite"),
            llm_timeout_seconds=_int(env.get("LLM_TIMEOUT_SECONDS"), "LLM_TIMEOUT_SECONDS", 20),
            llm_min_interval_seconds=_float(
                env.get("LLM_MIN_INTERVAL_SECONDS"),
                "LLM_MIN_INTERVAL_SECONDS",
                0,
            ),
            turn_deadline_seconds=_float(env.get("TURN_DEADLINE_SECONDS"), "TURN_DEADLINE_SECONDS", 15),
            allow_fake_provider=_bool(env.get("ALLOW_FAKE_PROVIDER"), "ALLOW_FAKE_PROVIDER", False),
            sop_today=_optional_date(env.get("SOP_TODAY")),
            consent_scenario=_consent(env.get("CONSENT_SCENARIO")),
            consent_poll_interval_seconds=_float(
                env.get("CONSENT_POLL_INTERVAL_SECONDS"),
                "CONSENT_POLL_INTERVAL_SECONDS",
                1.0,
            ),
            max_verification_attempts=_int(
                env.get("MAX_VERIFICATION_ATTEMPTS"),
                "MAX_VERIFICATION_ATTEMPTS",
                3,
            ),
            off_topic_human_threshold=_int(
                env.get("OFF_TOPIC_HUMAN_THRESHOLD"),
                "OFF_TOPIC_HUMAN_THRESHOLD",
                3,
            ),
            session_ttl_minutes=_int(env.get("SESSION_TTL_MINUTES"), "SESSION_TTL_MINUTES", 60),
            allow_ui_api_key=_bool(env.get("ALLOW_UI_API_KEY"), "ALLOW_UI_API_KEY", True),
            canned_strict_replies=_bool(env.get("CANNED_STRICT_REPLIES"), "CANNED_STRICT_REPLIES", True),
            session_token_budget=_int(env.get("SESSION_TOKEN_BUDGET"), "SESSION_TOKEN_BUDGET", 60000),
            trace_dir=_optional_str(env.get("TRACE_DIR")),
        )


def _optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if stripped == "":
        return None
    return stripped


def _str_or(value: str | None, default: str) -> str:
    parsed = _optional_str(value)
    if parsed is None:
        return default
    return parsed


def _thinking(value: str | None) -> Literal["disabled", "adaptive", "omit"]:
    parsed = _str_or(value, "disabled").lower()
    if parsed == "disabled" or parsed == "adaptive" or parsed == "omit":
        return parsed
    raise ValueError("ANTHROPIC_THINKING must be disabled, adaptive, or omit")


def _provider(value: str | None) -> LlmProvider:
    parsed = _str_or(value, "auto").lower()
    if parsed == "openai" or parsed == "anthropic" or parsed == "gemini" or parsed == "fake" or parsed == "auto":
        return parsed
    raise ValueError("LLM_PROVIDER must be openai, anthropic, gemini, fake, or auto")


def _first(env: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        parsed = _optional_str(env.get(name))
        if parsed is not None:
            return parsed
    return None


def _with_local_files(env: Mapping[str, str]) -> dict[str, str]:
    merged = dict(env)
    roots = [Path.cwd(), Path.cwd().parent]
    for root in roots:
        path = root / ".env"
        if not path.is_file():
            continue
        for key, value in _parse_env_file(path).items():
            merged.setdefault(key, value)
    return merged


def _parse_env_file(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped == "" or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        parsed[key.strip()] = value.strip().strip('"').strip("'")
    return parsed


def _consent(value: str | None) -> ConsentScenario:
    parsed = _str_or(value, "default").lower()
    if parsed == "default" or parsed == "timeout":
        return parsed
    raise ValueError("CONSENT_SCENARIO must be default or timeout")


def _bool(value: str | None, name: str, default: bool) -> bool:
    parsed = _optional_str(value)
    if parsed is None:
        return default
    lowered = parsed.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ValueError(f"{name} must be true or false")


def _int(value: str | None, name: str, default: int) -> int:
    parsed = _optional_str(value)
    if parsed is None:
        return default
    try:
        return int(parsed)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _float(value: str | None, name: str, default: float) -> float:
    parsed = _optional_str(value)
    if parsed is None:
        return default
    try:
        return float(parsed)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _optional_date(value: str | None) -> date | None:
    parsed = _optional_str(value)
    if parsed is None:
        return None
    try:
        return date.fromisoformat(parsed)
    except ValueError as exc:
        raise ValueError("SOP_TODAY must be an ISO date (YYYY-MM-DD)") from exc
