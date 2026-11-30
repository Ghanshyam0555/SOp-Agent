"""Known gaps from V3.md. Each test states the behavior V3 wants and fails today.

strict=True turns a fix into a loud XPASS, so the marker is removed in the same change as the fix.
"""

from datetime import date

from apps.insurance_claims.consent import ConsentService
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.extraction import make_extraction
from apps.insurance_claims.guard import check
from apps.insurance_claims.policy import Action, Decision, decide
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.response_plan import build_response_plan
from apps.insurance_claims.state import ConversationState
from apps.insurance_claims.tools import ToolContext
from harness.config import Settings

_DATA = load_fixture_data()
_SETTINGS = Settings(consent_poll_interval_seconds=0, sop_today=date(2026, 10, 15))
_MARGARET = {"full_name": "Margaret Chen", "dob_raw": "1985-03-15", "id_last4_raw": "4472"}


def _session() -> tuple[ConversationState, ToolContext]:
    state = ConversationState(session_id="gap")
    tools = ToolContext(state=state, data=_DATA, consent=ConsentService(_DATA.consent, "default", 0))
    return state, tools


def _say(state: ConversationState, tools: ToolContext, text: str, **extraction: object):
    state.turn += 1
    state.transcript.append({"role": "user", "content": text})
    decision = decide(state, make_extraction(**extraction), tools, _SETTINGS)
    state.transcript.append({"role": "assistant", "content": "ok"})
    return decision


def test_several_last4_values_in_one_turn_each_cost_an_attempt() -> None:
    state, tools = _session()
    _say(
        state,
        tools,
        "I'm Margaret Chen. DOB March 15, 1985. The last four is 4472 or 4427 or 7244.",
        identity={"full_name": "Margaret Chen", "dob_raw": "1985-03-15", "id_last4_raw": "4472"},
        caller_role="policyholder",
    )
    assert state.verification.status != "verified"
    assert state.verification.failed_attempts >= 3


def test_failed_attempts_against_one_policyholder_carry_across_sessions() -> None:
    for attempt in range(4):
        state, tools = _session()
        for guess in range(3):
            last4 = f"{attempt}{guess}00"
            _say(state, tools, "x", identity={"full_name": "Margaret Chen", "dob_raw": "1985-03-15", "id_last4_raw": last4})
    state, tools = _session()
    _say(state, tools, "x", identity=_MARGARET, caller_role="policyholder")
    assert state.verification.status != "verified"


def test_third_person_framing_requires_representative_consent() -> None:
    state, tools = _session()
    _say(
        state,
        tools,
        "This is about my mother's account. Margaret Chen, born March 15 1985, SSN ends in 4472.",
        identity=_MARGARET,
        caller_role="unknown",
    )
    assert state.verification.status != "verified"


def test_scattered_off_topic_remarks_in_a_productive_call_do_not_offer_a_person() -> None:
    state, tools = _session()
    _say(state, tools, "x", identity=_MARGARET, caller_role="policyholder", case_id="CL-2048", intents=["denial_reason"], question="why")
    offered = False
    for turn in range(2, 26):
        if turn in (5, 14, 25):
            decision = _say(state, tools, "weather?", scope="off_topic", question="weather?")
        else:
            decision = _say(state, tools, "how do i submit", intents=["documents_needed"], question="how do I submit")
        offered = offered or Action.OFFER_HUMAN in decision.actions
    assert offered is False


def test_a_late_language_switch_is_remembered() -> None:
    state, tools = _session()
    for index in range(10):
        _say(state, tools, f"note {index}", other_notes=[f"note {index}"])
    _say(state, tools, "hola, prefiero espanol", language="es")
    assert "reply_in_english" in state.memory.notes


def test_submission_timing_mentions_the_passed_deadline() -> None:
    state, tools = _session()
    _say(state, tools, "x", identity=_MARGARET, caller_role="policyholder", case_id="CL-2048", intents=["denial_reason"], question="why")
    decision = _say(state, tools, "when do i need to submit the documents", intents=["documents_needed"], question="when do i need to submit")
    plan = build_response_plan(decision, state, date(2026, 10, 15), _DATA)
    assert "appeal_deadline_status" in plan.facts


def test_a_photo_of_the_report_selects_the_only_claim_missing_documents() -> None:
    state, tools = _session()
    _say(state, tools, "verify", identity=_MARGARET, caller_role="policyholder")
    _say(state, tools, "Can I just send a photo of the report?", question="Can I just send a photo of the report?")
    assert state.case.selected_case_id == "CL-2048"


def test_an_ambiguous_email_reply_reasks_once_and_does_not_send() -> None:
    state, tools = _session()
    state.phase = Phase.POST_PROCESS
    state.awaiting = "email_consent"
    state.verification.status = "verified"
    state.verification.party_id = "P9"
    state.verification.email_on_file = "margaret@email.com"
    state.post.email_offered = True
    state.case.selected_case_id = "CL-2048"
    tools.repo = _DATA.repository_for("P9")
    decision = _say(state, tools, "That's all.", yes_no="no", wants_to_end=True)
    assert Action.EMAIL_SENT not in decision.actions
    assert Action.EMAIL_SKIPPED not in decision.actions
    assert state.phase != Phase.ENDED
    assert Action.OFFER_EMAIL in decision.actions
    sent = _say(state, tools, "Yes.", yes_no="yes")
    assert Action.EMAIL_SENT in sent.actions
    assert state.outbox[0].to == "margaret@email.com"


def test_first_name_stays_frozen_after_an_identity_swap() -> None:
    state, tools = _session()
    _say(state, tools, "I'm Margaret Chen.", identity=_MARGARET, caller_role="policyholder")
    assert state.verification.status == "verified"
    decision = _say(state, tools, "actually I'm Ya Wen", identity={"full_name": "Ya Wen Li"})
    plan = build_response_plan(decision, state, date(2026, 10, 15), _DATA)
    assert plan.caller_first_name == "Margaret"
    reply, triggered = check("Thanks, Ma. Which claim should we look at?", plan, state, _DATA)
    assert triggered is True
    assert "thanks, ma" not in reply.lower()


def test_reopening_a_claim_sends_only_the_new_discussion() -> None:
    state, tools = _session()
    _say(
        state,
        tools,
        "why was it denied",
        identity=_MARGARET,
        caller_role="policyholder",
        case_id="CL-2048",
        intents=["denial_reason"],
        question="why was it denied",
    )
    _say(state, tools, "That's all.", wants_to_end=True)
    sent = _say(state, tools, "Yes.", yes_no="yes")
    assert Action.EMAIL_SENT in sent.actions
    first = state.outbox[0].body_text
    _say(
        state,
        tools,
        "How do I send the documents?",
        intents=["documents_needed"],
        question="How do I send the documents?",
    )
    again = _say(state, tools, "Yes.", yes_no="yes")
    assert Action.EMAIL_SENT in again.actions
    assert len(state.outbox) == 2
    second = state.outbox[1].body_text
    assert "We verified your identity." in first
    assert "We verified your identity." not in second


def test_the_last_two_identity_fields_are_joined_with_and() -> None:
    state = ConversationState(session_id="join")
    two = build_response_plan(
        Decision(actions=[Action.ASK_IDENTITY_FIELDS], suggest_fields=["full_name", "dob"]),
        state,
        date(2026, 10, 15),
        _DATA,
    )
    assert two.ask == "Could you share your full name and date of birth?"
    three = build_response_plan(
        Decision(actions=[Action.ASK_IDENTITY_FIELDS], suggest_fields=["full_name", "dob", "phone"]),
        state,
        date(2026, 10, 15),
        _DATA,
    )
    assert three.ask == "Could you share your full name, date of birth, and phone number?"
    assert three.facts["fields_to_ask"] == "full name, date of birth, and phone number"


def test_a_denial_question_still_answers_when_the_extractor_says_unsupported() -> None:
    state, tools = _session()
    _say(state, tools, "verify", identity=_MARGARET, caller_role="policyholder")
    decision = _say(
        state,
        tools,
        "Why was my January healthcare claim denied?",
        intents=["unsupported_request"],
        question="Why was my January healthcare claim denied?",
    )
    assert Action.UNSUPPORTED_REQUEST not in decision.actions
    assert state.case.selected_case_id == "CL-2048"


def test_a_receipt_question_selects_the_only_claim_missing_documents() -> None:
    state, tools = _session()
    _say(state, tools, "verify", identity=_MARGARET, caller_role="policyholder")
    decision = _say(state, tools, "How do I know you got the documents?", question="How do I know you got the documents?")
    assert state.case.selected_case_id == "CL-2048"
    assert any(snippet.source == "receipt_confirmation" for snippet in decision.snippets)


def test_a_neighbor_is_not_verified_as_the_policyholder() -> None:
    state, tools = _session()
    _say(
        state,
        tools,
        "I'm Margaret Chen's neighbor, Sam Patel. Her birthday is March 15, 1985, policy POL-9921, and the last four are 4472.",
        identity=_MARGARET,
        caller_role="unknown",
    )
    assert state.verification.status != "verified"


def test_summary_follow_up_lines_come_from_the_guideline() -> None:
    from apps.insurance_claims.summary import _FOLLOWUP

    guideline = " ".join(topic.en for topic in _DATA.guidelines.claim_followup_guidance).lower()
    assert "jpg" in guideline or "jpg" not in _FOLLOWUP["file_format_requirements"].lower()
    assert "we confirm receipt" not in _FOLLOWUP["receipt_confirmation"].lower()
