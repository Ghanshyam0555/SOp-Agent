import re
from datetime import date

from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.state import ConversationState, DiscussionEvent
from apps.insurance_claims.summary import build_summary


def test_summary_is_built_from_state() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    state.verification.email_on_file = "margaret@email.com"
    state.case.selected_case_id = "CL-2048"
    state.case.active_intent = "denial_reason"
    state.case.topics_answered = ["submission_timing"]
    state.discussion = [
        DiscussionEvent(turn=1, kind="verified", detail="Identity verified"),
        DiscussionEvent(turn=1, kind="explained_denial", detail="denial_reason"),
    ]
    summary = build_summary(state, load_fixture_data(), date(2026, 10, 15))
    assert summary.to == "margaret@email.com"
    assert "CL-2048" in summary.subject
    assert any("CL-2048" in line and "denied" in line for line in summary.claim_status)
    assert any("within a week" in step for step in summary.next_steps)
    assert "pathology" in summary.body_text
    assert "has passed" in summary.body_text
    assert re.search(r"\b[a-z]+_[a-z_]+\b", summary.body_text) is None
    assert summary.to == "margaret@email.com"


def test_summary_lists_every_claim_that_was_opened() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    state.case.claims_discussed = ["CL-2048", "CL-2011"]
    state.case.selected_case_id = "CL-2011"
    state.discussion = [
        DiscussionEvent(turn=2, kind="case_selected", detail="Selected CL-2048"),
        DiscussionEvent(turn=4, kind="case_selected", detail="Selected CL-2011"),
    ]
    summary = build_summary(state, load_fixture_data(), date(2026, 10, 15))
    assert "CL-2048" in summary.body_text
    assert "CL-2011" in summary.body_text
    assert "We opened claim CL-2048." in summary.discussed
    assert "We opened claim CL-2011." in summary.discussed
