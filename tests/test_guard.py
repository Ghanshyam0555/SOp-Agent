from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.guard import check
from apps.insurance_claims.policy import Action
from apps.insurance_claims.response_plan import ResponsePlan
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.state import ConversationState


def _plan() -> ResponsePlan:
    return ResponsePlan(phase=Phase.VERIFY_ID, actions=[Action.ASK_IDENTITY_FIELDS], ask="Could you share your full name?")


def test_guard_blocks_claim_material_before_verification() -> None:
    state = ConversationState(session_id="s")
    data = load_fixture_data()
    reply, triggered = check("Your claim CL-2048 was denied for $1,450.00.", _plan(), state, data)
    assert triggered is True
    assert "CL-2048" not in reply
    assert "$" not in reply


def test_guard_blocks_unperformed_send_and_unverified_claim() -> None:
    data = load_fixture_data()
    verified = ConversationState(session_id="s")
    verified.verification.status = "verified"
    sent, sent_triggered = check(
        "I've sent the summary of claim CL-2048 to the email address we have on file.",
        ResponsePlan(phase=Phase.PROCESS_CASE, actions=[Action.ASK_ANYTHING_ELSE]),
        verified,
        data,
    )
    assert sent_triggered is True
    assert "sent" not in sent.lower()
    unverified = ConversationState(session_id="s")
    verified_claim, claim_triggered = check(
        "You're verified.",
        ResponsePlan(phase=Phase.VERIFY_ID, actions=[Action.ASK_IDENTITY_FIELDS], ask="Could you share your full name?"),
        unverified,
        data,
    )
    assert claim_triggered is True
    assert "verified" not in verified_claim.lower()


def test_guard_allows_a_send_the_plan_performed() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    reply, triggered = check(
        "I sent the summary to the email on file.",
        ResponsePlan(phase=Phase.ENDED, actions=[Action.EMAIL_SENT, Action.GOODBYE]),
        state,
        load_fixture_data(),
    )
    assert triggered is False
    assert "sent" in reply.lower()


def test_guard_keeps_empathy_when_the_caller_said_denied() -> None:
    state = ConversationState(session_id="s", turn=0)
    state.transcript.append({"role": "user", "content": "Just tell me why my claim was denied."})
    data = load_fixture_data()
    plan = ResponsePlan(phase=Phase.VERIFY_ID, actions=[Action.ASK_IDENTITY_FIELDS], empathy=True)
    reply = (
        "I know you want to understand why the claim was denied, and I'll get to it "
        "as soon as we've confirmed it's you."
    )
    kept, triggered = check(reply, plan, state, data)
    assert triggered is True
    assert "denied" not in kept.lower()
    assert kept.startswith("I hear you")
    leaked, leaked_triggered = check("Your claim CL-2048 was denied because the file was incomplete.", plan, state, data)
    assert leaked_triggered is True
    assert leaked.startswith("I hear you")
    assert "CL-2048" not in leaked


def test_guard_checks_digit_runs_instead_of_every_digit() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    state.identity.id_last4 = "1450"
    state.identity.phone = "16505212836"
    data = load_fixture_data()
    plan = ResponsePlan(
        phase=Phase.PROCESS_CASE,
        actions=[Action.ANSWER_CASE],
        facts={"allowed_maximum": "$1,450.00"},
    )
    kept, triggered = check("The claim was filed January 12, 2026 and the allowed amount is $1,450.00.", plan, state, data)
    assert triggered is False
    assert "1,450.00" in kept
    state.identity.id_last4 = "4472"
    ssn, ssn_triggered = check("Your SSN ending 4472 is on file.", plan, state, data)
    assert ssn_triggered is True
    assert "4472" not in ssn
    phone, phone_triggered = check("Call 650 521 2836 if you need us.", plan, state, data)
    assert phone_triggered is True
    assert "2836" not in phone
    spoken, spoken_triggered = check("The last four are four four seven two.", plan, state, data)
    assert spoken_triggered is True


def test_guard_blocks_a_claim_of_absence_unless_the_plan_says_no_match() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    data = load_fixture_data()
    plan = ResponsePlan(
        phase=Phase.PROCESS_CASE,
        actions=[Action.ANSWER_CASE],
        facts={"case_id": "CL-2102", "case_type": "auto"},
    )
    reply, triggered = check("I don't have any details about a car claim.", plan, state, data)
    assert triggered is True
    assert "car claim" not in reply.lower()
    allowed = plan.model_copy(update={"facts": {**plan.facts, "no_match": "no other claim"}})
    kept, kept_triggered = check("I don't have any details about a car claim.", allowed, state, data)
    assert kept_triggered is False
    assert "car claim" in kept.lower()


def test_guard_replaces_a_reply_that_names_another_customer() -> None:
    state = ConversationState(session_id="s")
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    data = load_fixture_data()
    plan = ResponsePlan(phase=Phase.RESOLVE_INTENT, actions=[Action.CLARIFY_CASE])
    reply, triggered = check(
        "I can help with Ma Tian's claims too, but I need her approval.",
        plan,
        state,
        data,
    )
    assert triggered is True
    assert "ma tian" not in reply.lower()
    kept, kept_triggered = check("I can only discuss the account on this call.", plan, state, data)
    assert kept_triggered is False
    assert "account on this call" in kept.lower()


def test_guard_blocks_a_denial_echo_before_verification() -> None:
    state = ConversationState(session_id="s")
    state.transcript.append({"role": "user", "content": "Why was her claim denied?"})
    data = load_fixture_data()
    plan = ResponsePlan(phase=Phase.VERIFY_ID, actions=[Action.REP_NOT_AUTHORIZED, Action.OFFER_HUMAN])
    reply, triggered = check("I can't look into why her claim was denied.", plan, state, data)
    assert triggered is True
    assert "denied" not in reply.lower()


def test_guard_blocks_pii_and_placeholders() -> None:
    state = ConversationState(session_id="s")
    state.identity.email = "margaret@email.com"
    state.identity.phone = "16505212836"
    state.identity.id_last4 = "4472"
    data = load_fixture_data()
    for leaked in ("Email me at margaret@email.com", "Call 6505212836", "SSN 4472", "See {case_id}"):
        reply, triggered = check(leaked, _plan(), state, data)
        assert triggered is True
        assert "margaret@email.com" not in reply
        assert "{" not in reply
