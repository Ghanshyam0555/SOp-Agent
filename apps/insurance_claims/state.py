from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from apps.insurance_claims.sop_spec import Phase

IdentityField = Literal["full_name", "dob", "phone", "email", "id_last4"]
Intent = Literal[
    "claim_status",
    "denial_reason",
    "documents_needed",
    "submission_followup",
    "payment_amount",
    "appeal",
    "list_claims",
    "unsupported_request",
]
Emotion = Literal["neutral", "frustrated", "angry", "anxious", "confused", "sad"]
Awaiting = Literal[
    "identity",
    "dob_clarification",
    "rep_details",
    "intent",
    "case_selection",
    "anything_else",
    "email_consent",
    "human_transfer_confirm",
    "none",
]


class IdentitySlots(BaseModel):
    full_name: str | None = None
    dob: date | None = None
    dob_ambiguous_raw: str | None = None
    dob_issue: Literal["ambiguous", "year", "format"] | None = None
    phone: str | None = None
    email: str | None = None
    id_last4: str | None = None
    policy_number: str | None = None
    policy_number_unparsed: bool = False
    full_ssn_given: bool = False
    refused: set[IdentityField] = Field(default_factory=set)
    unparsed_fields: set[IdentityField] = Field(default_factory=set)
    exhausted: set[IdentityField] = Field(default_factory=set)
    parse_failures: dict[str, int] = Field(default_factory=dict)

    def provided_fields(self) -> list[IdentityField]:
        fields: list[IdentityField] = []
        if self.full_name:
            fields.append("full_name")
        if self.dob is not None and self.dob_ambiguous_raw is None:
            fields.append("dob")
        if self.phone:
            fields.append("phone")
        if self.email:
            fields.append("email")
        if self.id_last4:
            fields.append("id_last4")
        return fields


class CallerContext(BaseModel):
    role: Literal["policyholder", "representative", "unknown"] = "unknown"
    first_name: str | None = None
    rep_name: str | None = None
    rep_relationship: str | None = None
    representative_record_found: bool | None = None


class VerificationState(BaseModel):
    status: Literal["unverified", "verified", "locked"] = "unverified"
    party_id: str | None = None
    failed_attempts: int = 0
    matched_fields: list[IdentityField] = Field(default_factory=list)
    consent_status: Literal["not_required", "pending", "approved", "timeout"] = "not_required"
    email_on_file: str | None = None


class CaseHints(BaseModel):
    case_type: Literal["healthcare", "dental", "auto"] | None = None
    status: Literal["denied", "closed", "open"] | None = None
    month: int | None = None
    year: int | None = None
    case_id: str | None = None


class Memory(BaseModel):
    intents: list[Intent] = Field(default_factory=list)
    case_hints: CaseHints = Field(default_factory=CaseHints)
    notes: list[str] = Field(default_factory=list)
    hint_source_turn: int | None = None
    declined_human_at_turn: int | None = None


class CaseState(BaseModel):
    active_intent: Intent | None = None
    selected_case_id: str | None = None
    candidate_case_ids: list[str] = Field(default_factory=list)
    claims_discussed: list[str] = Field(default_factory=list)
    topics_answered: list[str] = Field(default_factory=list)
    turn_intents: list[Intent] = Field(default_factory=list)


class ScopeState(BaseModel):
    off_topic_count: int = 0
    human_offered: bool = False
    off_topic_rounds: int = 0


class EmotionState(BaseModel):
    last: Emotion = "neutral"
    intensity: int = 0
    pushback_count: int = 0


class EmailSummary(BaseModel):
    to: str
    subject: str
    discussed: list[str] = Field(default_factory=list)
    claim_status: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    body_text: str


class SentEmail(BaseModel):
    to: str
    subject: str
    body_text: str


class PostProcessState(BaseModel):
    email_offered: bool = False
    decision: Literal["send", "skip"] | None = None
    sent: bool = False
    summary: EmailSummary | None = None
    email_reask_used: bool = False
    emailed_discussion_count: int = 0


class DiscussionEvent(BaseModel):
    turn: int
    kind: str
    detail: str


class ConversationState(BaseModel):
    session_id: str
    turn: int = 0
    phase: Phase = Phase.VERIFY_ID
    awaiting: Awaiting = "identity"
    identity: IdentitySlots = Field(default_factory=IdentitySlots)
    caller: CallerContext = Field(default_factory=CallerContext)
    verification: VerificationState = Field(default_factory=VerificationState)
    memory: Memory = Field(default_factory=Memory)
    case: CaseState = Field(default_factory=CaseState)
    scope: ScopeState = Field(default_factory=ScopeState)
    emotion: EmotionState = Field(default_factory=EmotionState)
    post: PostProcessState = Field(default_factory=PostProcessState)
    discussion: list[DiscussionEvent] = Field(default_factory=list)
    transcript: list[dict[str, str]] = Field(default_factory=list)
    outbox: list[SentEmail] = Field(default_factory=list)
    handoff_ticket_id: str | None = None
    pending_handoff: bool = False
    pending_email_change: bool = False
