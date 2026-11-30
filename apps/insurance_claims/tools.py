from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import NoReturn

from pydantic import BaseModel

from apps.insurance_claims.consent import ConsentResult, ConsentService
from apps.insurance_claims.data import Claim, FixtureData, PartyScopedRepository, Representative
from apps.insurance_claims.guidance import GroundedSnippet, alternative_guidance, build_guidance
from apps.insurance_claims.sop_spec import SOP
from apps.insurance_claims.state import ConversationState, Intent, SentEmail
from apps.insurance_claims.normalize import name_matches
from apps.insurance_claims.verification import VerificationResult, verify_identity as match_identity
from harness.trace import ToolCallRecord, mask_email, mask_name

_VERIFIED_ONLY = frozenset(
    {
        "list_claims",
        "get_claim",
        "get_followup_guidance",
        "get_document_guidance",
        "send_email_summary",
    }
)


class ToolNotAllowed(Exception):
    def __init__(self, name: str, reason: str) -> None:
        super().__init__(reason)
        self.tool_name = name
        self.reason = reason


class ClaimBrief(BaseModel):
    case_id: str
    case_type: str
    status: str
    created_at: date
    summary: str


class HandoffTicket(BaseModel):
    ticket_id: str
    reason: str


@dataclass
class ToolContext:
    state: ConversationState
    data: FixtureData
    consent: ConsentService
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    repo: PartyScopedRepository | None = None
    _ticket_seq: int = 0


def verify_identity(ctx: ToolContext) -> VerificationResult:
    _allow(ctx, "verify_identity")
    result = match_identity(ctx.state.identity, ctx.data.directory)
    _record(
        ctx,
        "verify_identity",
        {"fields": list(ctx.state.identity.provided_fields())},
        f"outcome={result.outcome} contradicted={result.contradicted_field_count}",
    )
    return result


def lookup_representative(ctx: ToolContext, party_id: str, rep_name: str) -> Representative | None:
    _allow(ctx, "lookup_representative")
    found: Representative | None = None
    for record in ctx.data.representatives:
        if record.buyer_party_id == party_id and _rep_name_matches(rep_name, record.rep_name):
            found = record
            break
    _record(
        ctx,
        "lookup_representative",
        {"party_id": party_id, "rep_name": mask_name(rep_name)},
        "found" if found is not None else "not_found",
    )
    return found


def request_policyholder_consent(ctx: ToolContext, party_id: str) -> ConsentResult:
    _allow(ctx, "request_policyholder_consent")
    result = ctx.consent.request(party_id)
    _record(
        ctx,
        "request_policyholder_consent",
        {"party_id": party_id},
        f"status={result.status} polls={result.polls}",
    )
    return result


def list_claims(ctx: ToolContext) -> list[ClaimBrief]:
    _allow(ctx, "list_claims")
    repo = _require_repo(ctx, "list_claims")
    briefs = [_brief(claim) for claim in repo.list_claims()]
    _record(ctx, "list_claims", {}, f"count={len(briefs)}")
    return briefs


def get_claim(ctx: ToolContext, case_id: str) -> Claim | None:
    _allow(ctx, "get_claim")
    repo = _require_repo(ctx, "get_claim")
    claim = repo.get_claim(case_id)
    _record(ctx, "get_claim", {"case_id": case_id}, "found" if claim is not None else "not_found")
    return claim


def get_followup_guidance(
    ctx: ToolContext,
    case_id: str,
    question: str,
    intent: Intent | None,
    topic_hint: str | None,
    utterance: str = "",
) -> list[GroundedSnippet]:
    _allow(ctx, "get_followup_guidance")
    claim = _claim_or_empty(ctx, case_id, "get_followup_guidance")
    if claim is None:
        return []
    snippets = build_guidance(claim, question, intent, topic_hint, [], ctx.data.guidelines, utterance)
    _record(ctx, "get_followup_guidance", {"case_id": case_id}, f"snippets={len(snippets)}")
    return snippets


def get_document_guidance(
    ctx: ToolContext,
    case_id: str,
    unavailable_docs: list[str],
) -> list[GroundedSnippet]:
    _allow(ctx, "get_document_guidance")
    claim = _claim_or_empty(ctx, case_id, "get_document_guidance")
    if claim is None:
        return []
    snippets = alternative_guidance(unavailable_docs, _latest_user_text(ctx), ctx.data.guidelines)
    _record(
        ctx,
        "get_document_guidance",
        {"case_id": case_id, "unavailable_count": len(unavailable_docs)},
        f"snippets={len(snippets)}",
    )
    return snippets


def send_email_summary(ctx: ToolContext, summary_to: str, subject: str, body_text: str) -> SentEmail:
    _allow(ctx, "send_email_summary")
    on_file = ctx.state.verification.email_on_file
    if on_file is None or summary_to.strip().lower() != on_file.strip().lower():
        _block(ctx, "send_email_summary", "recipient is not the email on file")
    sent = SentEmail(to=on_file, subject=subject, body_text=body_text)
    ctx.state.outbox.append(sent)
    ctx.state.post.sent = True
    _record(ctx, "send_email_summary", {"to": mask_email(on_file)}, "sent")
    return sent


def create_handoff_ticket(ctx: ToolContext, reason: str) -> HandoffTicket:
    _allow(ctx, "create_handoff_ticket")
    ctx._ticket_seq += 1
    ticket = HandoffTicket(ticket_id=f"HT-{ctx._ticket_seq:04d}", reason=reason)
    ctx.state.handoff_ticket_id = ticket.ticket_id
    _record(ctx, "create_handoff_ticket", {"reason": reason[:80]}, f"ticket={ticket.ticket_id}")
    return ticket


def _brief(claim: Claim) -> ClaimBrief:
    return ClaimBrief(
        case_id=claim.case_id,
        case_type=claim.case_type,
        status=claim.status,
        created_at=claim.created_at,
        summary=claim.summary,
    )


def _allow(ctx: ToolContext, name: str) -> None:
    allowed = SOP[ctx.state.phase].allowed_tools
    if name not in allowed:
        _block(ctx, name, f"not allowed in {ctx.state.phase}")
    if name in _VERIFIED_ONLY and ctx.state.verification.status != "verified":
        _block(ctx, name, "caller is not verified")


def _require_repo(ctx: ToolContext, name: str) -> PartyScopedRepository:
    repo = ctx.repo
    if (
        ctx.state.verification.status != "verified"
        or repo is None
        or repo.party_id != ctx.state.verification.party_id
    ):
        _block(ctx, name, "no party scope")
    return repo


def _claim_or_empty(ctx: ToolContext, case_id: str, name: str) -> Claim | None:
    repo = _require_repo(ctx, name)
    claim = repo.get_claim(case_id)
    if claim is None:
        _record(ctx, name, {"case_id": case_id}, "not_found")
    return claim


def _block(ctx: ToolContext, name: str, reason: str) -> NoReturn:
    ctx.tool_calls.append(
        ToolCallRecord(name=name, args={}, ok=False, result_summary=reason, blocked=True)
    )
    raise ToolNotAllowed(name, reason)


def _record(ctx: ToolContext, name: str, args: dict[str, object], summary: str) -> None:
    ctx.tool_calls.append(ToolCallRecord(name=name, args=args, ok=True, result_summary=summary, blocked=False))


def _rep_name_matches(given: str, record_name: str) -> bool:
    return name_matches(given, record_name, [])


def _latest_user_text(ctx: ToolContext) -> str:
    for message in reversed(ctx.state.transcript):
        if message.get("role") == "user":
            return message.get("content", "")
    return ""
