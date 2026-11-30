from apps.insurance_claims.agent import InsuranceAgent
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.fast_extract import fast_email_consent
from apps.insurance_claims.policy import Action
from apps.insurance_claims.responder import respond
from apps.insurance_claims.response_plan import ResponsePlan
from apps.insurance_claims.sop_spec import Phase
from harness.config import Settings
from harness.llm.fake import FakeLLM


def test_short_answers_skip_the_model_and_regex_keeps_the_format() -> None:
    from apps.insurance_claims.extraction import make_extraction
    from apps.insurance_claims.fast_extract import fast_short_reply, merge_structured

    transfer = fast_short_reply("Yes.", "human_transfer_confirm")
    assert transfer is not None and transfer.yes_no == "yes"
    done = fast_short_reply("That's all.", "anything_else")
    assert done is not None and done.wants_to_end is True
    assert fast_short_reply("No thanks.", "identity") is None
    base = make_extraction(identity={"email_raw": "someone@email.com", "dob_raw": "March fifteenth"})
    merged, changed = merge_structured(
        "My email is margaret@email.com and I was born 1985-03-15. Claim CL-2048.",
        base,
        "identity",
    )
    assert changed is True
    assert merged.identity.email_raw == "margaret@email.com"
    assert merged.identity.dob_raw == "1985-03-15"
    assert merged.case_id == "CL-2048"


def test_strict_steps_skip_the_responder() -> None:
    settings = Settings(consent_poll_interval_seconds=0, sop_today=__import__("datetime").date(2026, 10, 15))
    generates = {"count": 0}

    class Counting(FakeLLM):
        def generate(self, **kwargs: object) -> tuple[str, object]:
            generates["count"] += 1
            return super().generate(**kwargs)

    agent = InsuranceAgent(load_fixture_data(), settings)
    session, _greeting = agent.new_session(Counting(), "default")
    result = agent.handle_turn(session, "hello")
    assert generates["count"] == 0
    assert result.trace.extract_ms >= 0
    assert "verify" in result.reply.lower() or "identity" in result.reply.lower() or "share" in result.reply.lower()
    settings_off = settings.model_copy(update={"canned_strict_replies": False})
    agent_off = InsuranceAgent(load_fixture_data(), settings_off)
    session_off, _greeting = agent_off.new_session(Counting(), "default")
    agent_off.handle_turn(session_off, "hello")
    assert generates["count"] == 1


def test_short_email_answers_skip_the_model() -> None:
    yes = fast_email_consent("Yes please send it.", "email_consent")
    assert yes is not None
    assert yes.yes_no == "yes"
    assert yes.case_id is None
    assert yes.case_type is None
    no = fast_email_consent("No.", "email_consent")
    assert no is not None
    assert no.yes_no == "no"
    assert fast_email_consent("Yes, but what about my auto claim?", "email_consent") is None
    assert fast_email_consent("Yes.", "identity") is None


def test_email_yes_does_not_call_the_extractor() -> None:
    settings = Settings(consent_poll_interval_seconds=0, sop_today=__import__("datetime").date(2026, 10, 15))

    class Exploding(FakeLLM):
        def extract(self, **kwargs: object) -> tuple[object, object]:
            raise AssertionError("extractor ran")

    agent = InsuranceAgent(load_fixture_data(), settings)
    session, _greeting = agent.new_session(Exploding(), "default")
    state = session.state
    state.phase = Phase.POST_PROCESS
    state.awaiting = "email_consent"
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    state.verification.email_on_file = "margaret@email.com"
    state.case.selected_case_id = "CL-2048"
    state.post.email_offered = True
    session.tools.repo = load_fixture_data().repository_for("P9")
    result = agent.handle_turn(session, "Yes please send it")
    assert Action.EMAIL_SENT.value in result.trace.decision["actions"]
    assert result.trace.extraction_path == "fast"
    assert result.trace.llm_calls == [] or all(call.role != "extract" for call in result.trace.llm_calls)
    assert len(state.outbox) == 1
    assert state.phase == Phase.ENDED


def test_cut_off_reply_falls_back_to_the_template() -> None:
    plan = ResponsePlan(
        phase=Phase.PROCESS_CASE,
        actions=[Action.ASK_ANYTHING_ELSE],
        ask="Anything else about this claim?",
    )
    text, record = respond(FakeLLM(reply_fn=lambda _system, _messages: "The cla"), plan, [])
    assert record.error == "responder_truncated"
    assert "The cla" not in text
    assert text.endswith("?")
