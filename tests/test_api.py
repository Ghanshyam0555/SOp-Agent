import json
import logging

from fastapi.testclient import TestClient

from apps.insurance_claims.agent import _last_turn
from harness.config import Settings
from harness.trace import LLMCallRecord, TurnTrace
from server.main import create_app


def test_unhandled_errors_are_logged_without_the_request_body() -> None:
    app = create_app(Settings())

    @app.post("/boom")
    def boom() -> None:
        raise RuntimeError("caller said 4472")

    captured: list[str] = []
    logger = logging.getLogger("sop")

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = Capture()
    handler.setFormatter(logger.handlers[0].formatter)
    logger.addHandler(handler)
    try:
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post("/boom", json={"message": "my ssn is 9911"})
    finally:
        logger.removeHandler(handler)
    assert response.status_code == 500
    text = "\n".join(captured)
    payload = json.loads(captured[0])
    assert payload["message"] == "unhandled"
    assert payload["path"] == "/boom"
    assert payload["error_type"] == "RuntimeError"
    assert "9911" not in text
    assert "4472" not in text


def test_a_turn_log_has_no_caller_details() -> None:
    from apps.insurance_claims.agent import InsuranceAgent
    from apps.insurance_claims.data import load_fixture_data
    from harness.llm.fake import FakeLLM
    from harness.telemetry import METRICS

    before = METRICS.snapshot()["turns_total"]
    agent = InsuranceAgent(load_fixture_data(), Settings(consent_poll_interval_seconds=0))
    captured: list[str] = []
    logger = logging.getLogger("sop")

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    handler = Capture()
    handler.setFormatter(logger.handlers[0].formatter)
    logger.addHandler(handler)
    try:
        session, _greeting = agent.new_session(FakeLLM(), "default")
        agent.handle_turn(
            session,
            "Margaret Chen, born 1985-03-15, last four 4472, margaret@email.com",
        )
    finally:
        logger.removeHandler(handler)
    text = "\n".join(captured)
    assert "turn_completed" in text
    assert "4472" not in text
    assert "1985-03-15" not in text
    assert "margaret@" not in text
    assert METRICS.snapshot()["turns_total"] == before + 1


def test_ready_and_metrics() -> None:
    client = TestClient(create_app(Settings()))
    assert client.get("/ready").status_code == 200
    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    assert "turns_total" in metrics.json()
    plain = client.get("/api/metrics", headers={"Accept": "text/plain"})
    assert plain.text.startswith("turns_total")


def test_a_busy_session_is_rejected_and_delete_ends_it() -> None:
    client = TestClient(create_app(Settings(allow_fake_provider=True, consent_poll_interval_seconds=0)))
    created = client.post("/api/sessions", json={"provider": "fake"})
    session_id = created.json()["session_id"]
    record = client.app.state.sessions.get(session_id)
    assert record.lock.acquire(blocking=False)
    try:
        busy = client.post(f"/api/sessions/{session_id}/messages", json={"message": "hello"})
        assert busy.status_code == 409
    finally:
        record.lock.release()
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_health() -> None:
    client = TestClient(create_app(Settings()))
    response = client.get("/health")
    assert response.json() == {"status": "ok"}
    assert response.headers["content-security-policy"] == "default-src 'self'"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_a_session_stops_after_the_token_budget() -> None:
    from apps.insurance_claims.agent import InsuranceAgent
    from apps.insurance_claims.data import load_fixture_data
    from harness.llm.fake import FakeLLM
    from harness.trace import LLMCallRecord

    class Big(FakeLLM):
        def extract(self, **kwargs: object) -> tuple[object, LLMCallRecord]:
            parsed, record = super().extract(**kwargs)
            return parsed, record.model_copy(update={"input_tokens": 60000, "output_tokens": 0})

    agent = InsuranceAgent(load_fixture_data(), Settings(consent_poll_interval_seconds=0, session_token_budget=60000))
    session, _greeting = agent.new_session(Big(), "default")
    agent.handle_turn(session, "hello")
    calls = {"n": 0}

    class Counting(Big):
        def extract(self, **kwargs: object) -> tuple[object, LLMCallRecord]:
            calls["n"] += 1
            return super().extract(**kwargs)

    session.llm = Counting()
    result = agent.handle_turn(session, "another question")
    assert calls["n"] == 0
    assert result.trace.extraction_path == "budget"
    assert "HANDOFF" in result.trace.decision["actions"]


def test_over_budget_keeps_going_when_the_call_is_making_progress() -> None:
    from apps.insurance_claims.agent import InsuranceAgent
    from apps.insurance_claims.data import load_fixture_data
    from harness.llm.fake import FakeLLM
    from harness.trace import LLMCallRecord, TurnTrace

    agent = InsuranceAgent(load_fixture_data(), Settings(consent_poll_interval_seconds=0, session_token_budget=60000))
    session, _greeting = agent.new_session(FakeLLM(), "default")
    session.traces.append(
        TurnTrace(
            turn=1,
            phase_before="PROCESS_CASE",
            phase_after="PROCESS_CASE",
            awaiting_before="anything_else",
            decision={"actions": ["ANSWER_CASE"]},
            llm_calls=[
                LLMCallRecord(
                    role="extract",
                    provider="fake",
                    model="fake",
                    latency_ms=1,
                    input_tokens=60000,
                    output_tokens=0,
                    ok=True,
                )
            ],
        )
    )
    seen: dict[str, object] = {}

    class Counting(FakeLLM):
        def extract(self, **kwargs: object) -> tuple[object, LLMCallRecord]:
            seen["messages"] = kwargs["messages"]
            return super().extract(**kwargs)

    session.llm = Counting()
    result = agent.handle_turn(session, "How do I submit the documents?")
    assert "HANDOFF" not in result.trace.decision["actions"]
    messages = seen["messages"]
    assert isinstance(messages, list)
    assert any("Earlier:" in str(item.get("content")) for item in messages)


def test_last_turn_panel_shows_provider_failover() -> None:
    failed = LLMCallRecord(role="extract", provider="gemini", model="gemini", latency_ms=12, ok=False, error="429")
    recovered = LLMCallRecord(role="extract", provider="anthropic", model="claude", latency_ms=40, ok=True)
    shown = _last_turn(_trace([failed, recovered]))
    assert shown is not None
    assert shown["failover"] == "gemini → anthropic"
    quiet = _last_turn(_trace([LLMCallRecord(role="extract", provider="anthropic", model="claude", latency_ms=20, ok=True)]))
    assert quiet is not None
    assert quiet["failover"] is None


def _trace(calls: list[LLMCallRecord]) -> TurnTrace:
    return TurnTrace(turn=1, phase_before="VERIFY_ID", phase_after="VERIFY_ID", awaiting_before="none", llm_calls=calls)


def test_create_session_without_a_key_is_rejected() -> None:
    client = TestClient(create_app(Settings()))
    response = client.post("/api/sessions", json={})
    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "missing_api_key"
    assert "API key" in body["error"]["message"]


def test_fonts_load_from_this_app_without_inline_styles() -> None:
    client = TestClient(create_app(Settings()))
    page = client.get("/")
    html = page.text
    assert "fonts.googleapis.com" not in html
    assert "fonts.gstatic.com" not in html
    assert "style=" not in html
    css = client.get("/static/style.css")
    assert css.status_code == 200
    assert "@font-face" in css.text
    assert "fonts.gstatic.com" not in css.text
    font = client.get("/static/fonts/newsreader.woff2")
    assert font.status_code == 200
    assert font.content[:4] == b"wOF2"
    assert page.headers["content-security-policy"] == "default-src 'self'"


def test_new_sessions_are_limited_by_a_per_ip_token_bucket() -> None:
    client = TestClient(create_app(Settings(allow_fake_provider=True, consent_poll_interval_seconds=0)))
    codes = [client.post("/api/sessions", json={"provider": "fake"}).status_code for _ in range(6)]
    assert codes[:5] == [200, 200, 200, 200, 200]
    assert codes[5] == 429


def test_fake_provider_is_blocked_unless_allowed() -> None:
    client = TestClient(create_app(Settings()))
    response = client.post("/api/sessions", json={"provider": "fake"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "fake_disabled"


def test_fake_provider_can_chat_when_allowed() -> None:
    client = TestClient(create_app(Settings(allow_fake_provider=True, consent_poll_interval_seconds=0)))
    created = client.post("/api/sessions", json={"provider": "fake", "consent_scenario": "default"})
    assert created.status_code == 200
    payload = created.json()
    assert "full name" in payload["greeting"].lower()
    session_id = payload["session_id"]
    sent = client.post(f"/api/sessions/{session_id}/messages", json={"message": "hello"})
    assert sent.status_code == 200
    assert sent.json()["reply"]
    assert sent.json()["debug"]["phase"] == "VERIFY_ID"
    fetched = client.get(f"/api/sessions/{session_id}")
    assert fetched.status_code == 200
    assert len(fetched.json()["transcript"]) >= 2
    sop = client.get("/api/sop").json()
    verify = next(phase for phase in sop["phases"] if phase["phase"] == "VERIFY_ID")
    assert verify["freedom"] == "strict"
