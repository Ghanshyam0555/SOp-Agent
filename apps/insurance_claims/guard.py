from __future__ import annotations

import re

from apps.insurance_claims.data import FixtureData
from apps.insurance_claims.responder import template_fallback
from apps.insurance_claims.spoken import spoken_to_digits
from apps.insurance_claims.response_plan import ResponsePlan
from apps.insurance_claims.state import ConversationState

_CASE_ID = re.compile(r"CL-\d+", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?\d|\d+\.\d{2}")
_PLACEHOLDER = re.compile(r"\{[^{}]+\}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_STATUS_ASSERTION = re.compile(
    r"\byour claim\b.{0,40}\b(was|is|has been)\b.{0,20}\b(denied|approved|closed)\b",
    re.IGNORECASE,
)
_WRONG_GREETING = re.compile(r"\b[Tt]hanks,\s+([A-Z][a-z]+)\b")
_ABSENCE = re.compile(
    r"\b(?:do not|don't|dont)\s+have\b(?:\s+\w+){0,8}\s+(?:claims?|documents?|records?)\b"
    r"|\b(?:do not|don't|dont)\s+see\b(?:\s+\w+){0,6}\s+(?:claims?|documents?|records?)\b"
    r"|\b(?:no|not a|isn't a|is not a)\s+(?:\w+\s+){0,3}(?:claims?|documents?|records?)\b"
    r"|\b(?:claims?|documents?|records?)\s+(?:does not|doesn't|do not)\s+exist\b"
    r"|\bno record of\b"
    r"|\bnot on file\b",
    re.IGNORECASE,
)


_CLAIMED_ACTIONS: list[tuple[re.Pattern[str], frozenset]] = [
    (re.compile(r"\b(sent|emailed|e-mailed)\b.*\b(summary|email)\b", re.IGNORECASE), frozenset({"EMAIL_SENT"})),
    (re.compile(r"\btransferr(ed|ing)\b", re.IGNORECASE), frozenset({"HANDOFF"})),
    (re.compile(r"\bticket\b", re.IGNORECASE), frozenset({"HANDOFF"})),
    (re.compile(r"\bverified\b", re.IGNORECASE), frozenset({"CONFIRM_VERIFIED"})),
    (re.compile(r"\b(i|we|i've|we've)\s+submitted\b", re.IGNORECASE), frozenset({"EMAIL_SENT"})),
    (re.compile(r"\bescalat(ed|ing)\b", re.IGNORECASE), frozenset({"HANDOFF", "OFFER_HUMAN"})),
]


def check(reply: str, plan: ResponsePlan, state: ConversationState, data: FixtureData) -> tuple[str, bool]:
    if _violates(reply, plan, state, data):
        fallback = template_fallback(plan, state.turn)
        if _violates(fallback, plan, state, data):
            fallback = "I can help with your insurance claim, and I need to stay on the required step."
        return fallback, True
    return reply, False


def _violates(reply: str, plan: ResponsePlan, state: ConversationState, data: FixtureData) -> bool:
    if _PLACEHOLDER.search(reply):
        return True
    if _contains_raw_pii(reply, state, plan):
        return True
    if state.verification.status != "verified" and _contains_claim_material(reply, data, state):
        return True
    if state.verification.status == "verified" and _mentions_someone_elses_claim(reply, state, data):
        return True
    if _names_another_customer(reply, state, data):
        return True
    if _greets_a_different_name(reply, state):
        return True
    if _claims_unperformed_action(reply, plan):
        return True
    if _claims_absence(reply, plan):
        return True
    return False


def _claims_absence(reply: str, plan: ResponsePlan) -> bool:
    if "no_match" in plan.facts:
        return False
    return _ABSENCE.search(reply) is not None


def _claims_unperformed_action(reply: str, plan: ResponsePlan) -> bool:
    performed = {action.value for action in plan.actions}
    for pattern, required in _CLAIMED_ACTIONS:
        if pattern.search(reply) and performed.isdisjoint(required):
            return True
    return False


def _contains_claim_material(reply: str, data: FixtureData, state: ConversationState) -> bool:
    _ = state
    if _record_derived(reply, data):
        return True
    if _STATUS_ASSERTION.search(reply) is not None:
        return True
    lowered = reply.lower()
    if "claim" in lowered:
        for word in ("denied", "approved", "closed"):
            if re.search(rf"\b{word}\b", lowered):
                return True
    return False


def _record_derived(reply: str, data: FixtureData) -> bool:
    if _CASE_ID.search(reply):
        return True
    if _MONEY.search(reply):
        return True
    lowered = reply.lower()
    for claim in data.claims:
        if claim.case_id.lower() in lowered:
            return True
        if claim.denial_reason and len(claim.denial_reason) > 20 and claim.denial_reason.lower() in lowered:
            return True
        for name in claim.documents_needed:
            if name.lower() in lowered:
                return True
        for value in (claim.created_at, claim.appeal_deadline):
            if value is None:
                continue
            if value.isoformat() in reply:
                return True
            spoken = f"{value.strftime('%B')} {value.day}, {value.year}".lower()
            if spoken in lowered:
                return True
        for amount in (claim.net_pay, claim.net_fee, claim.allowed_max_amount, claim.expected_reimbursement_amount):
            if amount != "0.00" and amount in reply:
                return True
    return False


def _greets_a_different_name(reply: str, state: ConversationState) -> bool:
    frozen = state.caller.first_name
    if state.verification.status != "verified" or not frozen:
        return False
    match = _WRONG_GREETING.search(reply)
    return match is not None and match.group(1).lower() != frozen.lower()


def _names_another_customer(reply: str, state: ConversationState, data: FixtureData) -> bool:
    if state.verification.status != "verified" or state.verification.party_id is None:
        return False
    lowered = reply.lower()
    for person in data.policyholders:
        if person.party_id == state.verification.party_id:
            continue
        for name in (person.name, *person.name_aliases):
            if name and name.lower() in lowered:
                return True
    return False


def _mentions_someone_elses_claim(reply: str, state: ConversationState, data: FixtureData) -> bool:
    party_id = state.verification.party_id
    if party_id is None:
        return False
    own = {claim.case_id.upper() for claim in data.claims if claim.party_id == party_id}
    own.update(case_id.upper() for case_id in state.case.candidate_case_ids)
    if state.case.selected_case_id:
        own.add(state.case.selected_case_id.upper())
    mentioned = {match.group(0).upper() for match in _CASE_ID.finditer(reply)}
    return any(case_id not in own for case_id in mentioned)


def _contains_raw_pii(reply: str, state: ConversationState, plan: ResponsePlan) -> bool:
    slots = state.identity
    allowed = " ".join(plan.facts.values()).lower()
    found = _EMAIL.search(reply)
    if found and found.group(0).lower() not in allowed:
        return True
    if slots.email and slots.email.lower() in reply.lower():
        return True
    if state.verification.email_on_file and state.verification.email_on_file.lower() in reply.lower():
        return True
    allowed = re.sub(r"\D", "", " ".join(plan.facts.values()))
    runs = [re.sub(r"\D", "", run) for run in re.findall(r"\d[\d\s().-]{2,}\d", reply)]
    spoken = spoken_to_digits(reply)
    if spoken and slots.id_last4 and slots.id_last4 in spoken and slots.id_last4 not in allowed:
        return True
    for digits in runs:
        if digits == "" or digits in allowed:
            continue
        if slots.phone and (digits == slots.phone or digits == slots.phone[-10:]):
            return True
        if slots.id_last4 and (digits == slots.id_last4 or (len(digits) >= 7 and digits.endswith(slots.id_last4))):
            return True
    if slots.dob is not None:
        iso = slots.dob.isoformat()
        if iso in reply:
            return True
        spoken_date = f"{slots.dob.strftime('%B')} {slots.dob.day}, {slots.dob.year}".lower()
        if spoken_date in reply.lower():
            return True
    return False
