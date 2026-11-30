from __future__ import annotations

from datetime import date
from pathlib import Path
from decimal import Decimal

from pydantic import BaseModel, Field

from apps.insurance_claims.data import Claim, FixtureData
from apps.insurance_claims.glossary import glossary_answer
from apps.insurance_claims.guidance import GroundedSnippet
from apps.insurance_claims.policy import Action, Decision
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.state import ConversationState, Intent
from harness.trace import mask_email

_FAQ = (
    Path(__file__).resolve().parent / "prompts" / "verification_faq.md"
).read_text(encoding="utf-8").strip()

_FIELD_LABELS = {
    "full_name": "full name",
    "dob": "date of birth",
    "id_last4": "the last 4 digits of your SSN or national ID",
    "phone": "phone number",
    "email": "email address",
}


class ResponsePlan(BaseModel):
    phase: Phase
    actions: list[Action]
    facts: dict[str, str] = Field(default_factory=dict)
    snippets: list[GroundedSnippet] = Field(default_factory=list)
    ask: str | None = None
    empathy: bool = False
    explain_gate: str | None = None
    must_not: list[str] = Field(default_factory=list)
    caller_first_name: str | None = None


def build_response_plan(decision: Decision, state: ConversationState, today: date, data: FixtureData) -> ResponsePlan:
    verified = state.verification.status == "verified"
    facts: dict[str, str] = {}
    must_not: list[str] = []
    if not verified:
        must_not.append("claim details, claim ids, amounts, or claim status")
    else:
        facts.update(_case_facts(decision, state, today, data))
        if state.caller.role == "representative":
            facts["caller_role"] = "representative"
    if decision.suggest_fields:
        facts["fields_to_ask"] = _join_labels([_FIELD_LABELS[field] for field in decision.suggest_fields])
        facts["fields_still_available"] = ", ".join(
            _FIELD_LABELS[field] for field in _FIELD_LABELS if field not in state.identity.refused and field not in state.identity.provided_fields()
        )
    if decision.missing_fields:
        facts["missing_fields"] = ", ".join(_FIELD_LABELS[field] for field in decision.missing_fields)
    if Action.ANSWER_GENERAL_QUESTION in decision.actions:
        latest = ""
        for message in reversed(state.transcript):
            if message["role"] == "user":
                latest = message["content"]
                break
        facts["glossary"] = glossary_answer(latest)
    if decision.explain_gate == "verification":
        facts["verification_options"] = (
            "any 3 of: full name, date of birth, phone, email, last 4 of SSN or national ID"
        )
        facts["verification_why"] = _FAQ
    if "reply_in_english" in state.memory.notes:
        facts["reply_language"] = "Please continue in English."
    if "national_id_also_works" in state.memory.notes:
        facts["id_alternative"] = "A national ID last 4 also works."
    if state.identity.full_ssn_given:
        facts["ssn_note"] = "Only the last 4 digits are needed. Do not repeat the full number."
    if "phone" in state.identity.unparsed_fields:
        facts["phone_retry"] = "That phone number seemed to be missing a digit. Could you repeat it?"
    if decision.case_candidates and verified:
        facts["case_candidates"] = ", ".join(decision.case_candidates)
    if Action.OFFER_EMAIL in decision.actions and state.verification.email_on_file:
        facts["email_on_file"] = mask_email(state.verification.email_on_file)
    if Action.NO_CLAIMS_ON_FILE in decision.actions:
        facts["no_match"] = "no claims on file"
    if state.handoff_ticket_id and Action.HANDOFF in decision.actions:
        facts["ticket_id"] = state.handoff_ticket_id
    snippets = list(decision.snippets) if verified else []
    first_name = state.caller.first_name if verified else None
    return ResponsePlan(
        phase=state.phase,
        actions=list(decision.actions),
        facts=facts,
        snippets=snippets,
        ask=_ask(decision, state),
        empathy=decision.empathy,
        explain_gate=decision.explain_gate,
        must_not=must_not,
        caller_first_name=first_name,
    )


def claim_fact_sheet(
    claim: Claim,
    today: date,
    intent: Intent | None,
    intents: list[Intent] | None = None,
) -> dict[str, str]:
    wanted = list(dict.fromkeys([*(intents or []), *([intent] if intent else [])]))
    facts = {
        "case_id": claim.case_id,
        "case_type": claim.case_type,
        "filed_on": _long_date(claim.created_at),
        "status": claim.status,
        "summary": claim.summary,
    }
    denial = {"denial_reason", "appeal", "documents_needed", "submission_followup"}
    if any(item in denial for item in wanted) and claim.denial_reason:
        facts["denial_reason"] = claim.denial_reason
    if any(item in denial for item in wanted) and claim.documents_needed:
        facts["documents_needed"] = _human(claim.documents_needed)
    timing_on_denial = claim.status == "denied" and any(
        item in {"documents_needed", "submission_followup"} for item in wanted
    )
    deadline_wanted = any(item in {"appeal", "denial_reason"} for item in wanted) or timing_on_denial
    if deadline_wanted and claim.appeal_deadline is not None:
        facts["appeal_deadline"] = _long_date(claim.appeal_deadline)
        facts["appeal_deadline_status"] = _deadline_status(claim.appeal_deadline, today)
    if any(item in {"payment_amount", "claim_status"} for item in wanted):
        facts["amount_paid"] = _money(claim.net_pay)
        facts["expected_reimbursement"] = _money(claim.expected_reimbursement_amount)
        facts["allowed_maximum"] = _money(claim.allowed_max_amount)
        facts["fee_schedule_rate"] = _money(claim.net_fee)
    if len(wanted) > 1:
        facts["answer_in_order"] = ", then ".join(wanted)
    return facts


def _case_facts(decision: Decision, state: ConversationState, today: date, data: FixtureData) -> dict[str, str]:
    if state.verification.party_id is None:
        return {}
    case_id = decision.selected_case_id or state.case.selected_case_id
    if case_id is None:
        if state.case.candidate_case_ids:
            return {"claims_on_file": str(len(state.case.candidate_case_ids))}
        return {}
    claim = data.repository_for(state.verification.party_id).get_claim(case_id)
    if claim is None:
        return {}
    return claim_fact_sheet(claim, today, state.case.active_intent, state.case.turn_intents)


def _ask(decision: Decision, state: ConversationState) -> str | None:
    actions = decision.actions
    if Action.HANDOFF in actions or Action.GOODBYE in actions or Action.EMAIL_SENT in actions or Action.EMAIL_SKIPPED in actions:
        if Action.OFFER_EMAIL in actions and Action.HANDOFF not in actions and Action.EMAIL_SENT not in actions:
            return "Should I send the summary to the email on file?"
        return None
    if Action.CLARIFY_DOB_FORMAT in actions:
        return "Could you give your date of birth like March 15, 1985?"
    if Action.CLARIFY_DOB in actions:
        if state.identity.dob_issue == "year":
            return "Could you give the full 4-digit year?"
        return "Could you give that date with the month name and a 4-digit year?"
    if Action.OFFER_HUMAN in actions and state.awaiting == "human_transfer_confirm":
        return "Would you like me to transfer you to a claims representative?"
    if Action.OFFER_EMAIL in actions:
        return "Should I send the summary to the email on file?"
    if Action.CLARIFY_CASE in actions:
        return "Which claim should we look at?"
    if Action.ASK_INTENT in actions:
        return "What would you like to know about your claims?"
    if Action.ASK_IDENTITY_FIELDS in actions or Action.VERIFICATION_RETRY in actions:
        if decision.suggest_fields:
            labels = _join_labels([_FIELD_LABELS[field] for field in decision.suggest_fields])
            return f"Could you share your {labels}?"
        return "Could you share three of those details?"
    if Action.ASK_ANYTHING_ELSE in actions or Action.ANSWER_CASE in actions:
        return "Anything else about this claim?"
    if Action.ASK_REPHRASE in actions:
        return "Could you say that another way?"
    return None


def _join_labels(labels: list[str]) -> str:
    if len(labels) <= 1:
        return labels[0] if labels else ""
    if len(labels) == 2:
        return f"{labels[0]} and {labels[1]}"
    return f"{', '.join(labels[:-1])}, and {labels[-1]}"


def _long_date(value: date) -> str:
    return f"{value.strftime('%B')} {value.day}, {value.year}"


def _deadline_status(deadline: date, today: date) -> str:
    days = (deadline - today).days
    pretty = _long_date(deadline)
    if days < 0:
        return f"passed on {pretty}"
    return f"open until {pretty}, {days} days left"


def _money(value: str) -> str:
    return f"${Decimal(value):,.2f}"


def _human(documents: list[str]) -> str:
    labeled = [f"the {name}" for name in documents]
    if len(labeled) == 1:
        return labeled[0]
    if len(labeled) == 2:
        return f"{labeled[0]} and {labeled[1]}"
    return ", ".join(labeled[:-1]) + ", and " + labeled[-1]
