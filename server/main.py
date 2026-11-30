from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from apps.insurance_claims.agent import InsuranceAgent, ModelAuthError
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.sop_spec import SOP
from evals.metrics import live_scorecard
from harness.config import Settings
from harness.llm.factory import build_llm
from harness.logging import configure
from harness.session import SessionStore
from harness.telemetry import METRICS

STATIC_DIR = Path(__file__).resolve().parent / "static"
RESULTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "results"
_MAX_MESSAGES = 60
_BUCKET_CAPACITY = 5.0
_BUCKET_REFILL_SECONDS = 12.0

ProviderName = Literal["openai", "anthropic", "gemini", "fake", "auto"]
ConsentName = Literal["default", "timeout"]


class CreateSessionBody(BaseModel):
    provider: ProviderName | None = None
    api_key: str | None = None
    consent_scenario: ConsentName | None = None


class MessageBody(BaseModel):
    message: str = Field(default="")


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Claims support")
    logger = configure()
    resolved = settings if settings is not None else Settings.from_env()
    app.state.settings = resolved
    app.state.agent = InsuranceAgent(load_fixture_data(), resolved)
    app.state.sessions = SessionStore(resolved.session_ttl_minutes)
    app.state.session_hits = {}
    app.state.hit_lock = threading.Lock()

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_body(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error(422, "invalid_body", "The request body is not valid.")

    @app.exception_handler(Exception)
    async def unhandled(request: Request, _exc: Exception) -> JSONResponse:
        logger.exception(
            "unhandled",
            extra={"session_id": request.path_params.get("session_id"), "path": request.url.path},
        )
        return _error(500, "internal", "Something went wrong.")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        current: Settings = app.state.settings
        configured = bool(current.openai_api_key or current.anthropic_api_key or current.gemini_api_key)
        if app.state.agent.data is None or not (configured or current.allow_ui_api_key):
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.get("/api/metrics", response_model=None)
    def metrics(request: Request) -> JSONResponse | PlainTextResponse:
        snapshot = METRICS.snapshot()
        if "text/plain" in request.headers.get("accept", ""):
            lines = [f"turns_total {snapshot['turns_total']}"]
            return PlainTextResponse("\n".join(lines) + "\n")
        return JSONResponse(snapshot)

    @app.get("/api/analytics")
    def analytics() -> JSONResponse:
        live = live_scorecard(app.state.sessions.all(), app.state.agent.data)
        return JSONResponse({"live": live, "evals": _eval_scorecards(), "server": METRICS.snapshot()})

    @app.get("/api/meta")
    def meta() -> dict[str, object]:
        current: Settings = app.state.settings
        configured = [
            name
            for name, key in (
                ("openai", current.openai_api_key),
                ("anthropic", current.anthropic_api_key),
                ("gemini", current.gemini_api_key),
            )
            if key
        ]
        return {
            "providers": ["openai", "anthropic", "gemini"],
            "keys_configured": configured,
            "anthropic_workspace_configured": bool(current.anthropic_workspace_id),
            "allow_ui_api_key": current.allow_ui_api_key,
        }

    @app.get("/api/sop")
    def sop() -> dict[str, object]:
        phases = [
            {
                "phase": spec.phase.value,
                "freedom": spec.freedom.value,
                "goal": spec.goal,
                "allowed_tools": sorted(spec.allowed_tools),
                "exit_condition": spec.exit_condition,
            }
            for spec in SOP.values()
        ]
        return {"phases": phases}

    @app.post("/api/sessions")
    def create_session(body: CreateSessionBody, request: Request) -> JSONResponse:
        if not _allow_new_session(request):
            return _error(429, "rate_limited", "Too many new conversations from this network. Try again later.")
        current: Settings = app.state.settings
        provider = body.provider or current.llm_provider
        if provider == "fake" and not current.allow_fake_provider:
            return _error(400, "fake_disabled", "The fake provider is only available when ALLOW_FAKE_PROVIDER is set.")
        override = _pasted_key(body.api_key, current)
        try:
            llm = build_llm(current, api_key_override=override, provider_override=provider)
        except ValueError as exc:
            text = str(exc)
            if "no API key" in text:
                return _error(
                    400,
                    "missing_api_key",
                    "Provide an API key in the UI or set OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY.",
                )
            return _error(400, "bad_provider", text)
        scenario = body.consent_scenario or current.consent_scenario
        record, greeting = app.state.agent.new_session(llm, scenario)
        app.state.sessions.put(record)
        return JSONResponse(
            {
                "session_id": record.state.session_id,
                "greeting": greeting,
                "debug": app.state.agent.debug_view(record),
            }
        )

    @app.post("/api/sessions/{session_id}/messages")
    def post_message(session_id: str, body: MessageBody) -> JSONResponse:
        record = app.state.sessions.get(session_id)
        if record is None:
            return _error(404, "not_found", "That conversation is no longer available.")
        if record.message_count >= _MAX_MESSAGES:
            return _error(429, "rate_limited", "This conversation has reached the message limit.")
        if not record.lock.acquire(blocking=False):
            return _error(409, "busy", "This conversation is already answering.")
        try:
            try:
                result = app.state.agent.handle_turn(record, body.message)
            except ModelAuthError:
                return _error(401, "model_auth", "The model API key was rejected.")
        finally:
            record.lock.release()
        return JSONResponse(
            {
                "reply": result.reply,
                "debug": result.debug,
                "trace": result.trace.model_dump(),
            }
        )

    @app.delete("/api/sessions/{session_id}")
    def delete_session(session_id: str) -> JSONResponse:
        app.state.sessions.delete(session_id)
        return JSONResponse({"deleted": True})

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> JSONResponse:
        record = app.state.sessions.get(session_id)
        if record is None:
            return _error(404, "not_found", "That conversation is no longer available.")
        return JSONResponse(
            {
                "transcript": record.state.transcript,
                "debug": app.state.agent.debug_view(record),
                "traces": [trace.model_dump() for trace in record.traces],
            }
        )

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def _eval_scorecards() -> list[dict[str, object]]:
    cards: list[dict[str, object]] = []
    for path in sorted(RESULTS_DIR.glob("latest_*_scorecard.json")):
        try:
            cards.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    cards.sort(key=lambda card: str(card.get("generated_at", "")), reverse=True)
    return cards


def _pasted_key(raw: str | None, settings: Settings) -> str | None:
    if not settings.allow_ui_api_key or raw is None:
        return None
    key = raw.strip()
    return key or None


def _allow_new_session(request: Request) -> bool:
    host = request.client.host if request.client is not None else "unknown"
    now = time.time()
    lock: threading.Lock = request.app.state.hit_lock
    buckets: dict[str, tuple[float, float]] = request.app.state.session_hits
    with lock:
        tokens, updated = buckets.get(host, (_BUCKET_CAPACITY, now))
        tokens = min(_BUCKET_CAPACITY, tokens + (now - updated) / _BUCKET_REFILL_SECONDS)
        if tokens < 1:
            buckets[host] = (tokens, now)
            return False
        buckets[host] = (tokens - 1, now)
        return True


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


app = create_app()
