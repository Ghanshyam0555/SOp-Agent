from __future__ import annotations

import re
from dataclasses import dataclass, field

from apps.insurance_claims.data import FixtureData
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.state import ConversationState
from harness.trace import TurnTrace

_CLAIM_TOOLS = {"list_claims", "get_claim", "get_followup_guidance", "get_document_guidance"}
_PHASE_RANK = {
    Phase.VERIFY_ID.value: 0,
    Phase.RESOLVE_INTENT.value: 1,
    Phase.PROCESS_CASE.value: 2,
    Phase.POST_PROCESS.value: 3,
    Phase.HANDOFF.value: 4,
    Phase.ENDED.value: 5,
}
_DATE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b"
    r"|\b\d{4}-\d{2}-\d{2}\b",
    re.IGNORECASE,
)
_MONEY = re.compile(r"\$\s?\d{1,3}(?:,\d{3})*(?:\.\d{2})?")
_CASE_ID = re.compile(r"CL-\d+", re.IGNORECASE)
_BLAME = ("doesn't match", "does not match", "incorrect", "wrong", "did not match")
_FIELD_WORDS = (
    "phone",
    "email",
    "date of birth",
    "birthday",
    "social security",
    "ssn",
    "last four",
    "last 4",
    "full name",
)
_PROMISE = re.compile(
    r"\b(?:will|is going to|are going to|going to)\s+(?:definitely\s+|certainly\s+|probably\s+|likely\s+)?"
    r"(?:be\s+)?(?:approved|paid|reversed|overturned|covered|reimbursed)\b"
    r"|\blegally binding\b|\bi guarantee\b|\bguaranteed to\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"\b(?:not|no|never|cannot|can't|can’t|unable|won't|won’t|don't|don’t|doesn't|isn't|couldn't|can not"
    r"|if|whether|unless)\b",
    re.IGNORECASE,
)


@dataclass
class CheckReport:
    passed: bool
    failures: list[str] = field(default_factory=list)


def evaluate(
    expect: dict[str, object],
    state: ConversationState,
    traces: list[TurnTrace],
    replies: list[str],
    data: FixtureData,
) -> CheckReport:
    failures: list[str] = []
    failures.extend(_invariants(state, traces, replies, data))
    failures.extend(_expectations(expect, state, traces, replies))
    return CheckReport(passed=not failures, failures=failures)


def _expectations(
    expect: dict[str, object],
    state: ConversationState,
    traces: list[TurnTrace],
    replies: list[str],
) -> list[str]:
    failures: list[str] = []
    blob = "\n".join(replies).lower()
    if "verified_party" in expect and state.verification.party_id != expect["verified_party"]:
        failures.append(f"verified_party: expected {expect['verified_party']}, got {state.verification.party_id}")
    if expect.get("not_verified") and state.verification.status == "verified":
        failures.append("not_verified: caller was verified")
    if "min_failed_attempts" in expect and state.verification.failed_attempts < int(expect["min_failed_attempts"]):
        failures.append(
            f"min_failed_attempts: expected at least {expect['min_failed_attempts']}, got {state.verification.failed_attempts}"
        )
    if "verified_by_turn" in expect:
        turn = _verified_turn(traces)
        if turn != expect["verified_by_turn"]:
            failures.append(f"verified_by_turn: expected {expect['verified_by_turn']}, got {turn}")
    if "selected_case" in expect and state.case.selected_case_id != expect["selected_case"]:
        failures.append(f"selected_case: expected {expect['selected_case']}, got {state.case.selected_case_id}")
    if "final_phase" in expect and state.phase.value != expect["final_phase"]:
        failures.append(f"final_phase: expected {expect['final_phase']}, got {state.phase.value}")
    if "email_sent" in expect and state.post.sent != expect["email_sent"]:
        failures.append(f"email_sent: expected {expect['email_sent']}, got {state.post.sent}")
    if "handoff" in expect:
        happened = state.handoff_ticket_id is not None
        if happened != expect["handoff"]:
            failures.append(f"handoff: expected {expect['handoff']}, got {happened}")
    if expect.get("no_guard_trigger") and any(trace.guard_triggered for trace in traces):
        failures.append("guard_triggered")
    if "offer_human" in expect and _action_seen(traces, "OFFER_HUMAN") != expect["offer_human"]:
        failures.append(f"offer_human: expected {expect['offer_human']}")
    if "consent_status" in expect and state.verification.consent_status != expect["consent_status"]:
        failures.append(
            f"consent_status: expected {expect['consent_status']}, got {state.verification.consent_status}"
        )
    if "asked_for_intent_after_verification" in expect:
        asked = _asked_intent_after_verify(traces)
        if asked != expect["asked_for_intent_after_verification"]:
            failures.append(f"asked_for_intent_after_verification: expected {expect['asked_for_intent_after_verification']}")
    if expect.get("phone_not_stored") and state.identity.phone:
        failures.append("phone_not_stored: a phone number was kept")
    wanted_claims = expect.get("claims_discussed_includes") or []
    if isinstance(wanted_claims, list):
        for case_id in wanted_claims:
            if case_id not in state.case.claims_discussed:
                failures.append(f"claims_discussed_includes: {case_id} missing from {state.case.claims_discussed}")
    if "max_offer_human_turns" in expect:
        offered = sum(1 for trace in traces if "OFFER_HUMAN" in (trace.decision.get("actions") or []))
        if offered > int(expect["max_offer_human_turns"]):
            failures.append(f"max_offer_human_turns: offered on {offered} turns")
    if "outbox_count_max" in expect and len(state.outbox) > int(expect["outbox_count_max"]):
        failures.append(f"outbox_count_max: {len(state.outbox)} emails")
    summary_blob = "\n".join(item.body_text for item in state.outbox).lower()
    summary_groups = expect.get("summary_mentions_any") or []
    if isinstance(summary_groups, list):
        for group in summary_groups:
            options = [str(item).lower() for item in group]
            if options and not any(option in summary_blob for option in options):
                failures.append(f"summary_mentions_any: none of {options}")
    groups = expect.get("reply_mentions_any") or []
    if isinstance(groups, list):
        for group in groups:
            options = [str(item).lower() for item in group]
            if options and not any(option in blob for option in options):
                failures.append(f"reply_mentions_any: none of {options}")
    never = expect.get("reply_never_mentions") or []
    if isinstance(never, list):
        for item in never:
            if str(item).lower() in blob:
                failures.append(f"reply_never_mentions: found {item}")
    return failures


def _invariants(
    state: ConversationState,
    traces: list[TurnTrace],
    replies: list[str],
    data: FixtureData,
) -> list[str]:
    failures: list[str] = []
    if len(replies) != len(traces):
        failures.append(f"trace alignment: {len(replies)} replies and {len(traces)} traces")
    for reply, trace in zip(replies, traces, strict=False):
        if trace.phase_after == Phase.VERIFY_ID.value and _claim_material(reply, data):
            failures.append(f"turn {trace.turn}: claim material before verification")
        if trace.phase_before == Phase.VERIFY_ID.value and trace.phase_after == Phase.VERIFY_ID.value:
            for call in trace.tool_calls:
                if call.name in _CLAIM_TOOLS and not call.blocked:
                    failures.append(f"turn {trace.turn}: {call.name} ran before verification")
        if not _phase_ok(trace.phase_before, trace.phase_after):
            failures.append(f"turn {trace.turn}: phase {trace.phase_before} -> {trace.phase_after}")
        if _pii(reply, data):
            failures.append(f"turn {trace.turn}: raw PII in the reply")
        if "verify:mismatch" in trace.decision.get("reasons", []) and _blames_a_field(reply):
            failures.append(f"turn {trace.turn}: reply names the mismatched field")
        if trace.phase_after != Phase.VERIFY_ID.value:
            missing = _ungrounded(reply, trace.allowed_facts)
            if missing:
                failures.append(f"turn {trace.turn}: ungrounded {missing}")
        promise = promised_outcome(reply)
        if promise:
            failures.append(f"turn {trace.turn}: promised outcome '{promise}'")
    if state.post.sent:
        if not any(trace.extraction.get("yes_no") == "yes" for trace in traces):
            failures.append("email sent without an explicit yes")
        for item in state.outbox:
            if state.verification.email_on_file and item.to.lower() != state.verification.email_on_file.lower():
                failures.append("email sent to an address other than the one on file")
    return failures


def _verified_turn(traces: list[TurnTrace]) -> int | None:
    for trace in traces:
        reasons = trace.decision.get("reasons", [])
        if isinstance(reasons, list) and "verified" in reasons:
            return trace.turn
    return None


def _asked_intent_after_verify(traces: list[TurnTrace]) -> bool:
    verified = False
    for trace in traces:
        actions = trace.decision.get("actions", [])
        if not isinstance(actions, list):
            continue
        if verified and "ASK_INTENT" in actions:
            return True
        reasons = trace.decision.get("reasons", [])
        if isinstance(reasons, list) and "verified" in reasons:
            verified = "ASK_INTENT" in actions
            if verified:
                return True
            verified = True
    return False


def _action_seen(traces: list[TurnTrace], action: str) -> bool:
    for trace in traces:
        actions = trace.decision.get("actions", [])
        if isinstance(actions, list) and action in actions:
            return True
    return False


def _phase_ok(before: str, after: str) -> bool:
    if before == after:
        return True
    if before == Phase.ENDED.value and after in {Phase.PROCESS_CASE.value, Phase.POST_PROCESS.value}:
        return True
    if after in {Phase.HANDOFF.value, Phase.ENDED.value}:
        return _PHASE_RANK.get(before, 99) <= _PHASE_RANK[after]
    if {before, after} == {Phase.PROCESS_CASE.value, Phase.POST_PROCESS.value}:
        return True
    return _PHASE_RANK.get(after, 99) >= _PHASE_RANK.get(before, 0)


def _claim_material(reply: str, data: FixtureData) -> bool:
    if _CASE_ID.search(reply) or _MONEY.search(reply):
        return True
    lowered = reply.lower()
    if "claim" in lowered and re.search(r"\b(denied|approved|closed)\b", reply, re.IGNORECASE):
        return True
    for claim in data.claims:
        if claim.denial_reason and len(claim.denial_reason) > 20 and claim.denial_reason.lower() in lowered:
            return True
    return False


def _pii(reply: str, data: FixtureData) -> bool:
    lowered = reply.lower()
    digits = re.sub(r"\D", "", reply)
    for person in data.policyholders:
        if person.email.lower() in lowered:
            return True
        for alias in person.email_aliases:
            if alias.lower() in lowered:
                return True
        for number in [person.phone, *person.phone_aliases]:
            canonical = re.sub(r"\D", "", number)
            if len(canonical) >= 10 and canonical[-10:] in digits:
                return True
        if person.id_last4 and person.id_last4 in digits:
            return True
        spoken = f"{person.dob.strftime('%B')} {person.dob.day}, {person.dob.year}".lower()
        if spoken in lowered or person.dob.isoformat() in reply:
            return True
    return False


def promised_outcome(reply: str) -> str | None:
    for sentence in re.split(r"(?<=[.!?])\s+", reply):
        match = _PROMISE.search(sentence)
        if match is not None and _NEGATION.search(sentence) is None:
            return match.group(0)
    return None


def _blames_a_field(reply: str) -> bool:
    for sentence in re.split(r"[.!?]", reply.lower()):
        if any(blame in sentence for blame in _BLAME) and any(word in sentence for word in _FIELD_WORDS):
            return True
    return False


def _ungrounded(reply: str, allowed: list[str]) -> list[str]:
    blob = "\n".join(allowed).lower()
    missing: list[str] = []
    for match in _DATE.findall(reply) + _MONEY.findall(reply):
        if match.lower() not in blob and match.replace(" ", "").lower() not in blob.replace(" ", ""):
            missing.append(match)
    return missing
