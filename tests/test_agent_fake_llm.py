from apps.insurance_claims.agent import InsuranceAgent
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.extraction import make_extraction
from apps.insurance_claims.sop_spec import Phase
from harness.config import Settings
from harness.llm.fake import FakeLLM


def test_margaret_conversation_ends_with_an_email_and_no_guard_hit() -> None:
    settings = Settings(consent_poll_interval_seconds=0, sop_today=__import__("datetime").date(2026, 10, 15))
    extractions = [
        make_extraction(
            identity={
                "full_name": "Margaret Chen",
                "dob_raw": "1985-03-15",
                "id_last4_raw": "4472",
                "policy_number": "POL-9921",
            },
            caller_role="policyholder",
            intents=["denial_reason"],
            case_type="healthcare",
            case_status="denied",
            case_month=1,
            question="denied healthcare claim from January",
        ),
        make_extraction(question="Why was it denied?", intents=["denial_reason"], followup_topic="none"),
        make_extraction(
            question="How do I send the documents?",
            intents=["documents_needed"],
            followup_topic="submission_method",
        ),
        make_extraction(wants_to_end=True, question="That's all, thanks."),
        make_extraction(yes_no="yes"),
    ]
    agent = InsuranceAgent(load_fixture_data(), settings)
    session, greeting = agent.new_session(FakeLLM(extractions=extractions), "default")
    assert "full name" in greeting.lower()
    replies = []
    for text in [
        "I'm Margaret Chen.",
        "Why was it denied?",
        "How do I send the documents?",
        "That's all, thanks.",
        "Yes please send it.",
    ]:
        result = agent.handle_turn(session, text)
        replies.append(result.reply)
        assert result.trace.guard_triggered is False
    assert session.state.phase == Phase.ENDED
    assert session.state.post.sent is True
    assert session.state.outbox[0].to == "margaret@email.com"
    assert session.state.case.selected_case_id == "CL-2048"
    assert "CL-" not in replies[0] or session.state.verification.status == "verified"
    assert all(not trace.guard_triggered for trace in session.traces)
