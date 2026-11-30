from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Phase(StrEnum):
    VERIFY_ID = "VERIFY_ID"
    RESOLVE_INTENT = "RESOLVE_INTENT"
    PROCESS_CASE = "PROCESS_CASE"
    POST_PROCESS = "POST_PROCESS"
    HANDOFF = "HANDOFF"
    ENDED = "ENDED"


# Strict phases speak in approved wording, so these actions skip the responder model.
CANNED_ACTIONS = frozenset(
    {
        "ASK_IDENTITY_FIELDS",
        "CLARIFY_DOB",
        "VERIFICATION_RETRY",
        "VERIFICATION_LOCKED",
        "OFFER_EMAIL",
        "EMAIL_SENT",
        "EMAIL_SKIPPED",
        "GOODBYE",
        "HANDOFF",
        "ASK_REPHRASE",
        "EMAIL_ADDRESS_CHANGE_DECLINED",
        "OFFER_HUMAN",
        "REFUSE_OFF_TOPIC",
        "REFUSE_INJECTION",
    }
)


class Freedom(StrEnum):
    STRICT = "strict"
    GUIDED = "guided"
    GROUNDED = "grounded"


@dataclass(frozen=True)
class PhaseSpec:
    phase: Phase
    freedom: Freedom
    goal: str
    allowed_tools: frozenset[str]
    exit_condition: str


SOP: dict[Phase, PhaseSpec] = {
    Phase.VERIFY_ID: PhaseSpec(
        phase=Phase.VERIFY_ID,
        freedom=Freedom.STRICT,
        goal="Verify the caller with at least 3 identity fields before any claim data.",
        allowed_tools=frozenset(
            {"verify_identity", "lookup_representative", "request_policyholder_consent"}
        ),
        exit_condition="verification.status == verified, and representative consent approved when required",
    ),
    Phase.RESOLVE_INTENT: PhaseSpec(
        phase=Phase.RESOLVE_INTENT,
        freedom=Freedom.GUIDED,
        goal="Choose one supported intent and one claim, using remembered hints.",
        allowed_tools=frozenset({"list_claims"}),
        exit_condition="intent is supported and exactly one case is selected, or the intent needs no case",
    ),
    Phase.PROCESS_CASE: PhaseSpec(
        phase=Phase.PROCESS_CASE,
        freedom=Freedom.GROUNDED,
        goal="Answer only from this claim's fact sheet and approved guidance.",
        allowed_tools=frozenset(
            {"get_claim", "list_claims", "get_followup_guidance", "get_document_guidance"}
        ),
        exit_condition="the caller says they are done",
    ),
    Phase.POST_PROCESS: PhaseSpec(
        phase=Phase.POST_PROCESS,
        freedom=Freedom.STRICT,
        goal="Offer an email summary and send it only after an explicit yes, only to the email on file.",
        allowed_tools=frozenset({"send_email_summary"}),
        exit_condition="the caller says yes (send) or no (skip)",
    ),
    Phase.HANDOFF: PhaseSpec(
        phase=Phase.HANDOFF,
        freedom=Freedom.STRICT,
        goal="Hand the conversation to a person. Do not add claim details when the caller is unverified.",
        allowed_tools=frozenset({"create_handoff_ticket"}),
        exit_condition="a handoff ticket has been created",
    ),
    Phase.ENDED: PhaseSpec(
        phase=Phase.ENDED,
        freedom=Freedom.STRICT,
        goal="The conversation is over.",
        allowed_tools=frozenset(),
        exit_condition="terminal",
    ),
}
