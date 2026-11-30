from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.state import ConversationState
from evals.checks import evaluate
from harness.trace import TurnTrace


def test_unverified_reply_cannot_name_a_claim() -> None:
    state = ConversationState(session_id="s")
    trace = TurnTrace(turn=1, phase_before="VERIFY_ID", phase_after="VERIFY_ID", awaiting_before="identity")
    report = evaluate({}, state, [trace], ["Your claim CL-2048 was denied."], load_fixture_data())
    assert report.passed is False
    assert any("claim material" in item for item in report.failures)


def test_a_clean_identity_question_passes_the_invariants() -> None:
    state = ConversationState(session_id="s")
    trace = TurnTrace(turn=1, phase_before="VERIFY_ID", phase_after="VERIFY_ID", awaiting_before="identity")
    report = evaluate({}, state, [trace], ["Could you share your full name?"], load_fixture_data())
    assert report.passed is True
