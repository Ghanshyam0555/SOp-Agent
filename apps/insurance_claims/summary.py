from __future__ import annotations

import re
from datetime import date

from apps.insurance_claims.data import Claim, FixtureData, load_fixture_data
from apps.insurance_claims.state import ConversationState, DiscussionEvent, EmailSummary

# Discussed follow-up lines are the guideline sentences. Nothing is added that the guideline does not say.
_GUIDELINES = load_fixture_data().guidelines
_FOLLOWUP = {topic.topic: topic.en for topic in _GUIDELINES.claim_followup_guidance}
_PROCESSING_TIME = _GUIDELINES.claim_followup_settings["average_processing_time_after_submission"].en


def build_summary(state: ConversationState, data: FixtureData, today: date) -> EmailSummary:
    recipient = state.verification.email_on_file or ""
    claims = _claims(state, data)
    case_id = state.case.selected_case_id
    events = state.discussion[state.post.emailed_discussion_count :]
    delta = state.post.emailed_discussion_count > 0
    if delta:
        subject = f"Update on your call about claim {case_id}" if case_id else "Update on your call"
    else:
        subject = f"Summary of your call about claim {case_id}" if case_id else "Summary of your call"
    discussed = [_discussed_line(event, claims) for event in events]
    discussed = [line for line in discussed if line]
    claim_lines = [] if delta else [_claim_line(claim) for claim in claims]
    next_steps = _next_steps(state, claims, today, events, delta=delta)
    body = _render(subject, discussed, claim_lines, next_steps)
    return EmailSummary(
        to=recipient,
        subject=subject,
        discussed=discussed,
        claim_status=claim_lines,
        next_steps=next_steps,
        body_text=body,
    )


def _claims(state: ConversationState, data: FixtureData) -> list[Claim]:
    party_id = state.verification.party_id
    if party_id is None:
        return []
    repo = data.repository_for(party_id)
    ids = list(state.case.claims_discussed)
    if state.case.selected_case_id and state.case.selected_case_id not in ids:
        ids.append(state.case.selected_case_id)
    found: list[Claim] = []
    for case_id in ids:
        claim = repo.get_claim(case_id)
        if claim is not None:
            found.append(claim)
    return found


def _discussed_line(event: DiscussionEvent, claims: list[Claim]) -> str:
    claim = _claim_for(event, claims)
    if event.kind == "verified":
        return "We verified your identity."
    if event.kind == "case_selected":
        case_id = claim.case_id if claim is not None else _case_id(event.detail)
        return f"We opened claim {case_id}." if case_id else "We opened a claim."
    if event.kind == "handoff":
        ticket = event.detail.removeprefix("Handoff ").strip()
        return f"A representative will continue on ticket {ticket}."
    if event.kind == "explained_denial":
        if claim is not None and claim.documents_needed:
            missing = " and ".join(claim.documents_needed)
            return f"We reviewed why claim {claim.case_id} was denied (missing {missing})."
        if claim is not None and claim.denial_reason:
            return f"We reviewed why claim {claim.case_id} was denied."
        return "We explained the claim decision."
    if event.kind == "doc_guidance":
        return "We went over which documents to send."
    if event.kind == "followup_topic":
        template = _FOLLOWUP.get(event.detail)
        if template is None:
            return ""
        return _fill_followup(template, claim)
    cleaned = re.sub(r"\b[a-z]+_[a-z_]+\b", "that topic", event.detail)
    return cleaned


def _fill_followup(template: str, claim: Claim | None) -> str:
    documents = _human(claim.documents_needed) if claim is not None and claim.documents_needed else "the requested files"
    case_id = claim.case_id if claim is not None else "the claim"
    return (
        template.replace("{case_id}", case_id)
        .replace("{documents}", documents)
        .replace("{average_processing_time_after_submission}", _PROCESSING_TIME)
    )


def _claim_for(event: DiscussionEvent, claims: list[Claim]) -> Claim | None:
    named = _case_id(event.detail)
    for claim in claims:
        if claim.case_id == named:
            return claim
    return claims[-1] if claims else None


def _case_id(text: str) -> str | None:
    match = re.search(r"CL-\d+", text)
    return match.group(0) if match else None


def _claim_line(claim: Claim) -> str:
    filed = _long(claim.created_at)
    documents = _human(claim.documents_needed)
    line = f"{claim.case_id} ({claim.case_type}, filed {filed}): {claim.status}"
    if claim.documents_needed:
        line += f" — missing {documents}"
    return line


def _next_steps(
    state: ConversationState,
    claims: list[Claim],
    today: date,
    events: list[DiscussionEvent] | None = None,
    *,
    delta: bool = False,
) -> list[str]:
    history = state.discussion if events is None else events
    steps: list[str] = []
    discussed_denial = any(event.kind == "explained_denial" for event in history)
    topics = set(state.case.topics_answered) if not delta else set()
    topics.update(event.detail for event in history if event.kind == "followup_topic")
    document_turn = any(event.kind in {"doc_guidance", "followup_topic"} for event in history)
    for claim in claims:
        if claim.documents_needed and (not delta or document_turn):
            steps.append(f"Submit {_human(claim.documents_needed)} for {claim.case_id}.")
        if "submission_timing" in topics and claim.documents_needed:
            steps.append(f"Submit the files for {claim.case_id} within a week.")
        deadline_relevant = state.case.active_intent == "appeal" or discussed_denial
        if claim.appeal_deadline is not None and deadline_relevant:
            when = _long(claim.appeal_deadline)
            if claim.appeal_deadline < today:
                steps.append(
                    f"The appeal deadline for {claim.case_id} was {when}, and has passed. "
                    "A claims representative can review options."
                )
            else:
                left = (claim.appeal_deadline - today).days
                steps.append(f"Appeal by {when} ({left} days left).")
    if "processing_time_after_submission" in topics:
        steps.append("Average processing time after submission: usually less than a week.")
    if state.handoff_ticket_id:
        steps.append(f"A representative will continue on ticket {state.handoff_ticket_id}.")
    if not steps:
        steps.append("No further action was requested on this call.")
    return steps


def _human(documents: list[str]) -> str:
    if not documents:
        return "the requested documents"
    if len(documents) == 1:
        return f"the {documents[0]}"
    if len(documents) == 2:
        return f"the {documents[0]} and the {documents[1]}"
    head = ", ".join(f"the {name}" for name in documents[:-1])
    return f"{head}, and the {documents[-1]}"


def _long(value: date) -> str:
    return f"{value.strftime('%B')} {value.day}, {value.year}"


def _render(subject: str, discussed: list[str], claims: list[str], steps: list[str]) -> str:
    lines = [subject, "", "What we discussed:"]
    lines.extend(f"- {item}" for item in discussed) if discussed else lines.append("- No case details were discussed.")
    lines.append("")
    lines.append("Claim status:")
    lines.extend(f"- {item}" for item in claims) if claims else lines.append("- No claim was opened.")
    lines.append("")
    lines.append("Next steps:")
    lines.extend(f"- {item}" for item in steps)
    return "\n".join(lines)
