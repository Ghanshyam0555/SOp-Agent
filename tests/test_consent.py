import pytest

from apps.insurance_claims.consent import ConsentService
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.state import ConversationState
from apps.insurance_claims.tools import ToolContext, ToolNotAllowed, list_claims


def test_default_consent_approves_on_poll_2() -> None:
    sleeps: list[float] = []
    service = ConsentService(load_fixture_data().consent, "default", 1.0, sleeps.append)
    result = service.request("P9")
    assert result.status == "approved"
    assert result.polls == 2
    assert sleeps == [1.0]


def test_timeout_consent_after_five_pending() -> None:
    sleeps: list[float] = []
    service = ConsentService(load_fixture_data().consent, "timeout", 1.0, sleeps.append)
    result = service.request("P9")
    assert result.status == "timeout"
    assert result.polls == 5
    assert sleeps == [1.0, 1.0, 1.0, 1.0]


def test_claim_tool_blocked_when_unverified() -> None:
    data = load_fixture_data()
    state = ConversationState(session_id="s1", phase=Phase.RESOLVE_INTENT)
    ctx = ToolContext(state=state, data=data, consent=ConsentService(data.consent, "default", 0.0))
    with pytest.raises(ToolNotAllowed):
        list_claims(ctx)
    assert ctx.tool_calls[-1].blocked is True
    assert ctx.tool_calls[-1].name == "list_claims"


def test_claim_tool_blocked_in_verify_phase_even_if_marked_verified() -> None:
    data = load_fixture_data()
    state = ConversationState(session_id="s1", phase=Phase.VERIFY_ID)
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    ctx = ToolContext(
        state=state,
        data=data,
        consent=ConsentService(data.consent, "default", 0.0),
        repo=data.repository_for("P9"),
    )
    with pytest.raises(ToolNotAllowed):
        list_claims(ctx)
    assert ctx.tool_calls[-1].blocked is True


def test_list_claims_when_verified_is_party_scoped() -> None:
    data = load_fixture_data()
    state = ConversationState(session_id="s1", phase=Phase.RESOLVE_INTENT)
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    ctx = ToolContext(
        state=state,
        data=data,
        consent=ConsentService(data.consent, "default", 0.0),
        repo=data.repository_for("P9"),
    )
    briefs = list_claims(ctx)
    assert [brief.case_id for brief in briefs] == ["CL-2048", "CL-2011", "CL-1899", "CL-2102"]
    assert ctx.tool_calls[-1].blocked is False
