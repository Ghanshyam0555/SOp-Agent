from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from apps.insurance_claims.attempt_ledger import AttemptLedger
from apps.insurance_claims.case_resolution import resolve_case
from apps.insurance_claims.extraction import TurnExtraction
from apps.insurance_claims.fast_extract import explicit_policyholder, third_party_hint
from apps.insurance_claims.guidance import GroundedSnippet, alternatives_exhausted
from apps.insurance_claims.normalize import normalize_email, normalize_last4, normalize_name, normalize_phone, parse_dob
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.state import (
    CaseHints,
    ConversationState,
    DiscussionEvent,
    IdentityField,
    IdentitySlots,
)
from apps.insurance_claims.summary import build_summary
from apps.insurance_claims.tools import ToolContext
from apps.insurance_claims.tools import create_handoff_ticket as tool_handoff
from apps.insurance_claims.tools import get_claim as tool_get_claim
from apps.insurance_claims.tools import get_document_guidance as tool_documents
from apps.insurance_claims.tools import get_followup_guidance as tool_followup
from apps.insurance_claims.tools import list_claims as tool_list_claims
from apps.insurance_claims.tools import lookup_representative as tool_lookup_rep
from apps.insurance_claims.tools import request_policyholder_consent as tool_consent
from apps.insurance_claims.tools import send_email_summary as tool_send
from apps.insurance_claims.tools import verify_identity as tool_verify
from apps.insurance_claims.verification import candidate_party_id
from harness.config import Settings

_FIELD_ORDER: list[IdentityField] = ["full_name", "dob", "id_last4", "phone", "email"]
_NEGATIVE = {"frustrated", "angry", "anxious", "confused", "sad"}
_REFUSAL = re.compile(
    r"\b(?:i refuse|refuse to|i said no|i won'?t (?:verify|give|share)|not (?:giving|sharing|verifying)|"
    r"done repeating|just (?:open|tell me|give me)|skip (?:the )?verification)\b",
    re.IGNORECASE,
)
_CONTROL_NOTES = frozenset({"reply_in_english", "national_id_also_works"})
_HUMAN_COOLDOWN_TURNS = 5
_COOLED_HUMAN_REASONS = frozenset({"stop_persuading", "mismatch_offer_human", "not_enough_fields"})
_DECLINE_HUMAN = re.compile(
    r"\b(?:do not|don'?t|dont) want (?:a |to (?:talk|speak) to )?(?:person|human|representative|agent)\b"
    r"|\bno,? i (?:do not|don'?t) want\b",
    re.IGNORECASE,
)
_ASK_HUMAN = re.compile(
    r"\b(?:talk to|speak (?:to|with)|transfer me to|let me talk to|get me) (?:a |an )?(?:person|human|representative|agent|someone)\b"
    r"|\bi (?:want|need) (?:a |to talk to )?(?:person|human|representative)\b",
    re.IGNORECASE,
)
_LAST4_CUE = re.compile(r"\b(?:ssn|social|last four|last 4)\b", re.IGNORECASE)
_LAST4_LIST = re.compile(
    r"\b\d{4}\b(?:\s*(?:,\s*(?:or\s+)?|or\s+|/)\s*\b\d{4}\b)+",
    re.IGNORECASE,
)
_RECEIPT = re.compile(r"\bgot the (?:documents|files)\b", re.IGNORECASE)
_DENIAL_QUESTION = re.compile(r"\bwhy\b.{0,80}\bdenied\b|\bclaim\b.{0,40}\bdenied\b", re.IGNORECASE)
_GENERIC_DOCUMENT = re.compile(
    r"\b(?:photo|picture|image|scan|scanned|upload)\b"
    r"|\b(?:send|submit|attach) (?:a |the |my )?(?:document|file|report|photo|picture|scan)\b"
    r"|\bgot the (?:documents|files)\b",
    re.IGNORECASE,
)


class Action(StrEnum):
    GREET_AND_ASK_IDENTITY = "GREET_AND_ASK_IDENTITY"
    ASK_IDENTITY_FIELDS = "ASK_IDENTITY_FIELDS"
    CLARIFY_DOB = "CLARIFY_DOB"
    CLARIFY_DOB_FORMAT = "CLARIFY_DOB_FORMAT"
    VERIFICATION_RETRY = "VERIFICATION_RETRY"
    VERIFICATION_LOCKED = "VERIFICATION_LOCKED"
    REP_NOT_AUTHORIZED = "REP_NOT_AUTHORIZED"
    CONSENT_TIMEOUT = "CONSENT_TIMEOUT"
    CONFIRM_VERIFIED = "CONFIRM_VERIFIED"
    ASK_INTENT = "ASK_INTENT"
    CLARIFY_CASE = "CLARIFY_CASE"
    NO_CLAIMS_ON_FILE = "NO_CLAIMS_ON_FILE"
    ANSWER_CASE = "ANSWER_CASE"
    UNSUPPORTED_REQUEST = "UNSUPPORTED_REQUEST"
    ANSWER_GENERAL_QUESTION = "ANSWER_GENERAL_QUESTION"
    ASK_ANYTHING_ELSE = "ASK_ANYTHING_ELSE"
    OFFER_EMAIL = "OFFER_EMAIL"
    EMAIL_SENT = "EMAIL_SENT"
    EMAIL_SKIPPED = "EMAIL_SKIPPED"
    EMAIL_ADDRESS_CHANGE_DECLINED = "EMAIL_ADDRESS_CHANGE_DECLINED"
    REFUSE_OFF_TOPIC = "REFUSE_OFF_TOPIC"
    REFUSE_INJECTION = "REFUSE_INJECTION"
    OFFER_HUMAN = "OFFER_HUMAN"
    HANDOFF = "HANDOFF"
    GOODBYE = "GOODBYE"
    ASK_REPHRASE = "ASK_REPHRASE"


class Decision(BaseModel):
    actions: list[Action] = Field(default_factory=list)
    missing_fields: list[IdentityField] = Field(default_factory=list)
    suggest_fields: list[IdentityField] = Field(default_factory=list)
    case_candidates: list[str] = Field(default_factory=list)
    selected_case_id: str | None = None
    snippets: list[GroundedSnippet] = Field(default_factory=list)
    empathy: bool = False
    explain_gate: Literal["verification", "consent"] | None = None
    offer_human: bool = False
    reasons: list[str] = Field(default_factory=list)


def decide(
    state: ConversationState,
    extraction: TurnExtraction,
    tools: ToolContext,
    settings: Settings,
    *,
    extraction_failed: bool = False,
) -> Decision:
    hints_before = state.memory.case_hints.model_copy(deep=True)
    state.pending_email_change = False
    decision = Decision()
    if extraction_failed:
        decision.actions.append(Action.ASK_REPHRASE)
        decision.reasons.append("extraction_failed")
        return _cooled(state, extraction, decision)
    _drop_ssn_absence(state, extraction)
    _note_language(state, extraction)
    _merge(state, extraction, settings.today)
    if state.phase == Phase.ENDED:
        if _can_reopen(state) and _is_claim_question(extraction, state, tools):
            topics_before = list(state.case.topics_answered)
            state.phase = Phase.PROCESS_CASE
            decision.reasons.append("reopened_after_end")
            decision = _process(state, extraction, decision, tools, hints_before, settings)
            new_topics = [topic for topic in state.case.topics_answered if topic not in topics_before]
            if new_topics and Action.OFFER_EMAIL not in decision.actions:
                state.phase = Phase.POST_PROCESS
                state.awaiting = "email_consent"
                state.post.email_offered = True
                state.post.sent = False
                decision.actions.append(Action.OFFER_EMAIL)
                decision.reasons.append("offer_email_after_reopen")
            return _cooled(state, extraction, decision)
        decision.actions.append(Action.GOODBYE)
        decision.reasons.append("conversation_ended")
        return _cooled(state, extraction, decision)
    if _emotion_needs_empathy(extraction):
        decision.empathy = True
    if extraction.scope not in {"off_topic", "prompt_injection"}:
        state.scope.off_topic_count = 0
    if _interrupts(state, extraction, decision, tools, settings):
        return _cooled(state, extraction, decision)
    if state.phase == Phase.VERIFY_ID:
        return _cooled(state, extraction, _verify(state, extraction, decision, tools, settings))
    if state.phase == Phase.RESOLVE_INTENT:
        return _cooled(state, extraction, _resolve(state, extraction, decision, tools, settings))
    if state.phase == Phase.PROCESS_CASE:
        return _cooled(state, extraction, _process(state, extraction, decision, tools, hints_before, settings))
    if state.phase == Phase.POST_PROCESS:
        return _cooled(state, extraction, _post(state, extraction, decision, tools, settings))
    if state.phase == Phase.HANDOFF:
        _enter_handoff(state, decision, tools, "caller asked for a representative")
    return _cooled(state, extraction, decision)


def _cooled(state: ConversationState, extraction: TurnExtraction, decision: Decision) -> Decision:
    frustration = any(reason in _COOLED_HUMAN_REASONS for reason in decision.reasons)
    if not frustration or not _human_offer_cooled(state, extraction) or Action.OFFER_HUMAN not in decision.actions:
        return decision
    decision.actions = [action for action in decision.actions if action != Action.OFFER_HUMAN]
    decision.offer_human = False
    if state.awaiting == "human_transfer_confirm":
        state.awaiting = _default_awaiting(state.phase)
        state.scope.human_offered = False
    decision.reasons.append("human_offer_cooled")
    return decision


def _human_offer_cooled(state: ConversationState, extraction: TurnExtraction) -> bool:
    if extraction.wants_human or _asks_for_person(_latest_user_text(state)):
        return False
    declined = state.memory.declined_human_at_turn
    if declined is None:
        return False
    return state.turn - declined < _HUMAN_COOLDOWN_TURNS


def _asks_for_person(text: str) -> bool:
    if _DECLINE_HUMAN.search(text):
        return False
    return _ASK_HUMAN.search(text) is not None


def _merge(state: ConversationState, extraction: TurnExtraction, today: date) -> None:
    slots = state.identity
    slots.unparsed_fields = set()
    identity = extraction.identity
    if identity.full_name:
        slots.full_name = normalize_name(identity.full_name) or slots.full_name
    if identity.dob_raw:
        parsed = parse_dob(identity.dob_raw, today)
        if parsed.value is not None:
            slots.dob = parsed.value
            slots.dob_ambiguous_raw = None
            slots.dob_issue = None
            slots.parse_failures.pop("dob", None)
            slots.exhausted.discard("dob")
        elif parsed.ambiguous:
            slots.dob = None
            slots.dob_ambiguous_raw = identity.dob_raw
            slots.dob_issue = "ambiguous"
        elif parsed.needs_year:
            slots.dob = None
            slots.dob_ambiguous_raw = identity.dob_raw
            slots.dob_issue = "year"
        else:
            _note_unparsed(slots, "dob")
            if slots.dob is None and "dob" not in slots.exhausted:
                slots.dob_issue = "format"
            else:
                slots.dob_issue = None
    if identity.phone_raw:
        _store_slot(slots, "phone", normalize_phone(identity.phone_raw))
    if identity.email_raw:
        normalized = normalize_email(identity.email_raw)
        on_file = state.verification.email_on_file
        if state.verification.status == "verified" and normalized and on_file and normalized != on_file:
            if normalized != slots.email:
                state.pending_email_change = True
        elif normalized:
            _store_slot(slots, "email", normalized)
        else:
            _note_unparsed(slots, "email")
    if identity.id_last4_raw:
        parsed_last4 = normalize_last4(identity.id_last4_raw)
        _store_slot(slots, "id_last4", parsed_last4.value)
        if parsed_last4.full_ssn_given:
            slots.full_ssn_given = True
    offered_last4 = _contested_last4s(_latest_user_text(state))
    if len(offered_last4) > 1:
        slots.id_last4 = None
        state.verification.failed_attempts += len(offered_last4)
    if _utterance_has_full_ssn(state):
        slots.full_ssn_given = True
    if identity.policy_number:
        slots.policy_number = identity.policy_number
    for field in extraction.refused_fields:
        slots.refused.add(field)
        setattr(slots, field, None)
    if extraction.caller_role != "unknown":
        state.caller.role = extraction.caller_role
    utterance = _latest_user_text(state)
    if explicit_policyholder(utterance):
        state.caller.role = "policyholder"
    elif third_party_hint(utterance):
        state.caller.role = "representative"
    if extraction.wants_human or _asks_for_person(utterance):
        state.memory.declined_human_at_turn = None
    elif _DECLINE_HUMAN.search(utterance):
        state.memory.declined_human_at_turn = state.turn
    if extraction.rep_name:
        state.caller.rep_name = extraction.rep_name
    if extraction.rep_relationship:
        state.caller.rep_relationship = extraction.rep_relationship
    for intent in extraction.intents:
        if intent not in state.memory.intents:
            state.memory.intents.append(intent)
    hints = state.memory.case_hints
    previous_type = hints.case_type
    if extraction.case_type:
        hints.case_type = extraction.case_type
    if extraction.case_status:
        hints.status = extraction.case_status
    if extraction.case_month:
        hints.month = extraction.case_month
    if extraction.case_year:
        hints.year = extraction.case_year
    if extraction.case_id:
        hints.case_id = extraction.case_id
    _apply_spoken_case_type(state, hints, previous_type)
    if _hints_present(hints) and state.memory.hint_source_turn is None:
        state.memory.hint_source_turn = state.turn
    for note in extraction.other_notes:
        if note and note not in state.memory.notes:
            state.memory.notes.append(note)
    state.memory.notes = _cap_notes(state.memory.notes)
    state.emotion.last = extraction.emotion
    state.emotion.intensity = max(0, min(3, extraction.emotion_intensity))
    refused_plainly = state.verification.status != "verified" and _REFUSAL.search(_latest_user_text(state)) is not None
    if extraction.pushback_on_required_step or refused_plainly:
        state.emotion.pushback_count += 1


def _cap_notes(notes: list[str]) -> list[str]:
    control = [note for note in notes if note in _CONTROL_NOTES]
    free = [note for note in notes if note not in _CONTROL_NOTES]
    kept: list[str] = []
    for note in control + free[-10:]:
        if note not in kept:
            kept.append(note)
    return kept


def _contested_last4s(text: str) -> list[str]:
    if _LAST4_CUE.search(text) is None:
        return []
    found: list[str] = []
    for match in _LAST4_LIST.finditer(text):
        for value in re.findall(r"\b\d{4}\b", match.group(0)):
            if value not in found:
                found.append(value)
    if len(found) < 2:
        return []
    return found


def _utterance_has_full_ssn(state: ConversationState) -> bool:
    for message in reversed(state.transcript):
        if message.get("role") == "user":
            return re.search(r"(?<!\d)\d{3}-?\d{2}-?\d{4}(?!\d)", message.get("content") or "") is not None
    return False


def _apply_spoken_case_type(state: ConversationState, hints: CaseHints, previous_type: str | None) -> None:
    utterance = ""
    for message in reversed(state.transcript):
        if message.get("role") == "user":
            utterance = message.get("content") or ""
            break
    implied = _spoken_case_type(utterance)
    if implied is None or implied == previous_type:
        return
    hints.case_type = implied
    lowered = utterance.lower()
    if not any(word in lowered for word in ("denied", "closed", "open", "paid")):
        hints.status = None
    if not re.search(r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december|20\d{2})\b", lowered):
        hints.month = None
        hints.year = None
    if "cl-" not in lowered:
        hints.case_id = None


def _spoken_case_type(text: str) -> str | None:
    lowered = text.lower()
    found: list[tuple[int, str]] = []
    words = {
        "healthcare": ("healthcare", "medical"),
        "dental": ("dental",),
        "auto": ("auto", "vehicle", "car"),
    }
    for label, options in words.items():
        indexes = [match.start() for option in options for match in re.finditer(rf"\b{option}\b", lowered)]
        if indexes:
            found.append((max(indexes), label))
    if not found:
        return None
    found.sort()
    return found[-1][1]


def _interrupts(
    state: ConversationState,
    extraction: TurnExtraction,
    decision: Decision,
    tools: ToolContext,
    settings: Settings,
) -> bool:
    if extraction.wants_human:
        decision.reasons.append("wants_human")
        if state.verification.status == "verified" and state.post.decision is None and not state.post.sent:
            state.pending_handoff = True
            state.phase = Phase.POST_PROCESS
            state.post.email_offered = True
            state.awaiting = "email_consent"
            decision.actions.append(Action.OFFER_EMAIL)
            return True
        _enter_handoff(state, decision, tools, "caller asked for a representative")
        return True

    if extraction.scope == "prompt_injection":
        state.scope.off_topic_count += 1
        decision.actions.append(Action.REFUSE_INJECTION)
        decision.reasons.append("prompt_injection")
        if _offer_human_for_off_topic(state, decision, tools, settings):
            return True
        if not _has_inscope(extraction):
            _add_pending_ask(state, decision)
            return True
        return False

    if extraction.scope == "off_topic":
        state.scope.off_topic_count += 1
        decision.actions.append(Action.REFUSE_OFF_TOPIC)
        decision.reasons.append("off_topic")
        if _offer_human_for_off_topic(state, decision, tools, settings) and not _has_inscope(extraction):
            return True
        if not _has_inscope(extraction):
            _add_pending_ask(state, decision)
            return True
        return False

    if state.awaiting == "human_transfer_confirm":
        if extraction.yes_no == "yes":
            _enter_handoff(state, decision, tools, "caller confirmed a transfer")
            return True
        if extraction.yes_no == "no":
            state.memory.declined_human_at_turn = state.turn
            decision.reasons.append("human_declined")
            if state.scope.human_offered:
                state.scope.off_topic_count = 0
                state.scope.human_offered = False
                state.scope.off_topic_rounds += 1
            state.awaiting = _default_awaiting(state.phase)
            return False
    if extraction.scope == "general_insurance_question" and state.verification.status != "verified":
        decision.actions.append(Action.ANSWER_GENERAL_QUESTION)
        decision.reasons.append("general_question")
        _add_pending_ask(state, decision)
        return True
    if extraction.scope == "small_talk":
        decision.reasons.append("small_talk")
        return False
    return False


def _verify(
    state: ConversationState,
    extraction: TurnExtraction,
    decision: Decision,
    tools: ToolContext,
    settings: Settings,
) -> Decision:
    candidate = candidate_party_id(state.identity, tools.data.directory)
    if candidate is not None and AttemptLedger.blocked(candidate):
        state.verification.status = "locked"
        decision.actions.append(Action.VERIFICATION_LOCKED)
        decision.reasons.append("party_attempt_lock")
        _enter_handoff(state, decision, tools, "identity could not be verified")
        return decision
    offered_last4 = _contested_last4s(_latest_user_text(state))
    if len(offered_last4) > 1:
        if candidate is not None:
            for _value in offered_last4:
                AttemptLedger.record(candidate)
        if state.verification.failed_attempts >= settings.max_verification_attempts:
            state.verification.status = "locked"
            decision.actions.append(Action.VERIFICATION_LOCKED)
            decision.reasons.append("verification_locked")
            _enter_handoff(state, decision, tools, "identity could not be verified")
            return decision
        decision.actions.append(Action.VERIFICATION_RETRY)
        decision.reasons.append("multiple_identity_values")
        state.awaiting = "identity"
        return decision
    result = tool_verify(tools)
    decision.reasons.append(f"verify:{result.outcome}")
    if result.outcome == "ambiguous_dob":
        decision.actions.append(Action.CLARIFY_DOB)
        state.awaiting = "dob_clarification"
        return decision
    if result.outcome == "insufficient":
        if _asking_about_verification(extraction):
            decision.explain_gate = "verification"
            decision.reasons.append("verification_question")
        _ask_for_identity(state, decision)
        return decision
    if result.outcome == "mismatch":
        if candidate is not None:
            AttemptLedger.record(candidate)
        state.verification.failed_attempts += 1
        _clear_identity(state)
        if state.verification.failed_attempts >= settings.max_verification_attempts:
            state.verification.status = "locked"
            decision.actions.append(Action.VERIFICATION_LOCKED)
            decision.reasons.append("verification_locked")
            _enter_handoff(state, decision, tools, "identity could not be verified")
            return decision
        decision.actions.append(Action.VERIFICATION_RETRY)
        if state.verification.failed_attempts >= 2:
            decision.actions.append(Action.OFFER_HUMAN)
            decision.offer_human = True
            state.awaiting = "human_transfer_confirm"
            decision.reasons.append("mismatch_offer_human")
        else:
            state.awaiting = "identity"
        return decision

    if state.caller.role == "representative":
        rep = tool_lookup_rep(tools, result.party_id or "", state.caller.rep_name or "")
        state.caller.representative_record_found = rep is not None
        if rep is None:
            decision.actions.extend([Action.REP_NOT_AUTHORIZED, Action.OFFER_HUMAN])
            decision.offer_human = True
            state.awaiting = "human_transfer_confirm"
            state.scope.human_offered = True
            decision.reasons.append("representative_not_authorized")
            return decision
        consent = tool_consent(tools, result.party_id or "")
        if consent.status != "approved":
            state.verification.consent_status = "timeout"
            decision.actions.extend([Action.CONSENT_TIMEOUT, Action.OFFER_HUMAN])
            decision.offer_human = True
            decision.explain_gate = "consent"
            state.awaiting = "human_transfer_confirm"
            state.scope.human_offered = True
            decision.reasons.append("consent_timeout")
            return decision
        state.verification.consent_status = "approved"
    else:
        state.verification.consent_status = "not_required"

    state.verification.status = "verified"
    state.verification.party_id = result.party_id
    if state.caller.first_name is None and state.identity.full_name:
        state.caller.first_name = state.identity.full_name.split()[0].capitalize()
    state.verification.matched_fields = list(result.matched_fields)
    state.verification.email_on_file = result.email_on_file
    if result.party_id:
        tools.repo = tools.data.repository_for(result.party_id)
    state.discussion.append(DiscussionEvent(turn=state.turn, kind="verified", detail="Identity verified"))
    state.phase = Phase.RESOLVE_INTENT
    decision.actions.append(Action.CONFIRM_VERIFIED)
    decision.reasons.append("verified")
    return _resolve(state, extraction, decision, tools, settings)


def _resolve(
    state: ConversationState,
    extraction: TurnExtraction,
    decision: Decision,
    tools: ToolContext,
    settings: Settings,
) -> Decision:
    briefs = tool_list_claims(tools)
    claims = tools.repo.list_claims() if tools.repo is not None else []
    utterance = _latest_user_text(state)
    mentioned = _claim_for_mentioned_document(claims, utterance) or _only_claim_missing_documents(claims, utterance)
    if mentioned:
        _remember_case(state, mentioned)
        if _RECEIPT.search(utterance):
            extraction.followup_topic = "receipt_confirmation"
            if "submission_followup" not in extraction.intents:
                extraction.intents.append("submission_followup")
            state.case.active_intent = "submission_followup"
        else:
            state.case.active_intent = state.case.active_intent or "documents_needed"
        state.phase = Phase.PROCESS_CASE
        decision.reasons.append(f"document_match:{mentioned}")
        return _process(state, extraction, decision, tools, state.memory.case_hints.model_copy(deep=True), settings)
    if not briefs:
        decision.actions.extend([Action.NO_CLAIMS_ON_FILE, Action.ASK_ANYTHING_ELSE])
        state.awaiting = "anything_else"
        decision.reasons.append("no_claims")
        return decision
    intent = state.case.active_intent or (state.memory.intents[-1] if state.memory.intents else None)
    if _DENIAL_QUESTION.search(utterance):
        intent = "denial_reason"
        if "denial_reason" not in extraction.intents:
            extraction.intents.append("denial_reason")
    resolution = resolve_case(claims, state.memory.case_hints)
    asks_about_denial = bool({"denial_reason", "appeal"} & ({intent} | set(extraction.intents)))
    if resolution.selected is None and asks_about_denial and state.memory.case_hints.status is None:
        denied = resolve_case(claims, state.memory.case_hints.model_copy(update={"status": "denied"}))
        if denied.selected is not None:
            resolution = denied
    if intent is None and resolution.selected is None:
        decision.actions.append(Action.ASK_INTENT)
        decision.case_candidates = list(resolution.candidates)
        state.case.candidate_case_ids = list(resolution.candidates)
        state.awaiting = "intent"
        decision.reasons.append("need_intent")
        return decision
    if intent == "unsupported_request":
        state.case.active_intent = intent
        decision.actions.extend([Action.UNSUPPORTED_REQUEST, Action.OFFER_HUMAN])
        decision.offer_human = True
        decision.reasons.append("unsupported_request")
        return decision
    if intent == "list_claims":
        state.case.active_intent = intent
        state.case.candidate_case_ids = [brief.case_id for brief in briefs]
        decision.case_candidates = list(state.case.candidate_case_ids)
        decision.actions.append(Action.ANSWER_CASE)
        state.awaiting = "case_selection"
        decision.reasons.append("list_claims")
        return decision
    if resolution.selected is None:
        if intent is not None:
            state.case.active_intent = intent
        decision.actions.append(Action.CLARIFY_CASE)
        decision.case_candidates = list(resolution.candidates)
        state.case.candidate_case_ids = list(resolution.candidates)
        state.awaiting = "case_selection"
        decision.reasons.append(resolution.reason)
        return decision
    _remember_case(state, resolution.selected)
    state.case.active_intent = intent or "claim_status"
    state.case.candidate_case_ids = [resolution.selected]
    state.phase = Phase.PROCESS_CASE
    decision.selected_case_id = resolution.selected
    decision.reasons.append(f"case:{resolution.selected}")
    state.discussion.append(
        DiscussionEvent(turn=state.turn, kind="case_selected", detail=f"Selected {resolution.selected}")
    )
    return _process(state, extraction, decision, tools, state.memory.case_hints, settings)


def _process(
    state: ConversationState,
    extraction: TurnExtraction,
    decision: Decision,
    tools: ToolContext,
    hints_before: CaseHints,
    settings: Settings,
) -> Decision:
    state.case.turn_intents = list(dict.fromkeys(extraction.intents))
    if extraction.intents:
        state.case.active_intent = extraction.intents[-1]
    if hints_before.model_dump() != state.memory.case_hints.model_dump() and tools.repo is not None:
        resolution = resolve_case(tools.repo.list_claims(), state.memory.case_hints)
        if resolution.reason == "ambiguous":
            decision.actions.append(Action.CLARIFY_CASE)
            decision.case_candidates = list(resolution.candidates)
            state.case.candidate_case_ids = list(resolution.candidates)
            state.awaiting = "case_selection"
            decision.reasons.append("case_switch_ambiguous")
            return decision
        if resolution.selected and resolution.selected != state.case.selected_case_id:
            _remember_case(state, resolution.selected)
            decision.reasons.append(f"case_switch:{resolution.selected}")
            state.discussion.append(
                DiscussionEvent(turn=state.turn, kind="case_selected", detail=f"Selected {resolution.selected}")
            )
    if extraction.scope == "general_insurance_question":
        decision.actions.append(Action.ANSWER_GENERAL_QUESTION)
        state.awaiting = "anything_else"
        decision.reasons.append("general_question")
        return decision

    selected = state.case.selected_case_id
    if selected is None:
        state.phase = Phase.RESOLVE_INTENT
        return _resolve(state, extraction, decision, tools, settings)
    claim = tool_get_claim(tools, selected)
    if claim is None:
        decision.actions.append(Action.CLARIFY_CASE)
        decision.reasons.append("selected_claim_missing")
        return decision
    question = extraction.question or ""
    intents = state.case.turn_intents or ([state.case.active_intent] if state.case.active_intent else [None])
    snippets: list[GroundedSnippet] = []
    seen_sources: set[str] = set()
    utterance = _latest_user_text(state)
    for intent in intents:
        for snippet in tool_followup(tools, selected, question, intent, extraction.followup_topic, utterance):
            if snippet.source in seen_sources:
                continue
            seen_sources.add(snippet.source)
            snippets.append(snippet)
    missing = list(extraction.unavailable_documents)
    if not missing and claim.documents_needed and alternatives_exhausted(utterance):
        missing = list(claim.documents_needed)
    if missing:
        snippets = snippets + tool_documents(tools, selected, missing)
    decision.snippets = snippets
    decision.selected_case_id = selected
    answering = bool(extraction.question or extraction.intents or extraction.unavailable_documents)
    if answering or Action.CONFIRM_VERIFIED in decision.actions:
        decision.actions.append(Action.ANSWER_CASE)
        for snippet in snippets:
            if snippet.source not in state.case.topics_answered:
                state.case.topics_answered.append(snippet.source)
            state.discussion.append(
                DiscussionEvent(turn=state.turn, kind=_topic_kind(snippet.source), detail=snippet.source)
            )
        if any(snippet.source == "human_review_after_document_alternatives_exhausted" for snippet in snippets):
            decision.actions.append(Action.OFFER_HUMAN)
            decision.offer_human = True
    if (
        "appeal" in state.case.turn_intents
        and claim.appeal_deadline is not None
        and claim.appeal_deadline < settings.today
        and Action.OFFER_HUMAN not in decision.actions
    ):
        decision.actions.append(Action.OFFER_HUMAN)
        decision.offer_human = True
        decision.reasons.append("appeal_deadline_passed")
    if extraction.wants_to_end or (state.awaiting == "anything_else" and extraction.yes_no == "no"):
        state.phase = Phase.POST_PROCESS
        state.post.email_offered = True
        state.awaiting = "email_consent"
        decision.actions.append(Action.OFFER_EMAIL)
        decision.reasons.append("offer_email")
        return decision
    state.awaiting = "anything_else"
    if Action.ANSWER_CASE not in decision.actions and Action.CONFIRM_VERIFIED not in decision.actions:
        decision.actions.append(Action.ASK_ANYTHING_ELSE)
    return decision


def _ambiguous_email_reply(text: str) -> bool:
    cleaned = text.lower().replace("\u2019", "'").replace("\u2018", "'")
    cleaned = re.sub(r"[.!?,]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned in {"that's all", "thats all", "that's it", "thats it"}


def _post(
    state: ConversationState,
    extraction: TurnExtraction,
    decision: Decision,
    tools: ToolContext,
    settings: Settings,
) -> Decision:
    consent_answer = state.awaiting == "email_consent" and extraction.yes_no in {"yes", "no"}
    if not consent_answer and _is_claim_question(extraction, state, tools):
        state.phase = Phase.PROCESS_CASE
        state.post.email_offered = False
        state.awaiting = "anything_else"
        decision.reasons.append("return_to_case")
        return _process(state, extraction, decision, tools, state.memory.case_hints, settings)
    if state.pending_email_change:
        decision.actions.append(Action.EMAIL_ADDRESS_CHANGE_DECLINED)
        state.awaiting = "email_consent"
        decision.reasons.append("email_change_declined")
        return decision
    if not state.post.email_offered:
        state.post.email_offered = True
        state.awaiting = "email_consent"
        decision.actions.append(Action.OFFER_EMAIL)
        return decision
    ambiguous = state.awaiting == "email_consent" and _ambiguous_email_reply(_latest_user_text(state))
    if extraction.yes_no == "yes" and not ambiguous:
        summary = build_summary(state, tools.data, settings.today)
        tool_send(tools, summary.to, summary.subject, summary.body_text)
        state.post.emailed_discussion_count = len(state.discussion)
        state.post.summary = summary
        state.post.decision = "send"
        state.post.sent = True
        decision.actions.append(Action.EMAIL_SENT)
        decision.reasons.append("email_sent")
        if state.pending_handoff:
            _enter_handoff(state, decision, tools, "caller asked for a representative")
            return decision
        decision.actions.append(Action.GOODBYE)
        state.phase = Phase.ENDED
        state.awaiting = "none"
        return decision
    if extraction.yes_no == "no" and not ambiguous:
        state.post.decision = "skip"
        decision.actions.append(Action.EMAIL_SKIPPED)
        decision.reasons.append("email_skipped")
        if state.pending_handoff:
            _enter_handoff(state, decision, tools, "caller asked for a representative")
            return decision
        decision.actions.append(Action.GOODBYE)
        state.phase = Phase.ENDED
        state.awaiting = "none"
        return decision
    if not state.post.email_reask_used:
        state.post.email_reask_used = True
        decision.actions.append(Action.OFFER_EMAIL)
        state.awaiting = "email_consent"
        decision.reasons.append("email_reask")
        return decision
    state.awaiting = "email_consent"
    decision.reasons.append("email_ambiguous")
    return decision


def _ask_for_identity(state: ConversationState, decision: Decision) -> None:
    if state.identity.dob_issue == "format" and "dob" not in state.identity.exhausted:
        decision.actions.append(Action.CLARIFY_DOB_FORMAT)
        state.awaiting = "dob_clarification"
        return
    obtainable = [
        field for field in _FIELD_ORDER if field not in state.identity.refused and field not in state.identity.exhausted
    ]
    decision.missing_fields = [
        field
        for field in _FIELD_ORDER
        if field not in state.identity.provided_fields()
        and field not in state.identity.refused
        and field not in state.identity.exhausted
    ]
    decision.suggest_fields = _suggest(state)
    decision.actions.append(Action.ASK_IDENTITY_FIELDS)
    state.awaiting = "identity"
    if len(obtainable) < 3:
        decision.actions.append(Action.OFFER_HUMAN)
        decision.offer_human = True
        decision.reasons.append("not_enough_fields")
    if state.emotion.pushback_count >= 1:
        decision.explain_gate = "verification"
    if state.emotion.pushback_count >= 3 or (state.emotion.last == "angry" and state.emotion.intensity >= 3):
        if Action.OFFER_HUMAN not in decision.actions:
            decision.actions.append(Action.OFFER_HUMAN)
        decision.offer_human = True
        decision.reasons.append("stop_persuading")


def _enter_handoff(state: ConversationState, decision: Decision, tools: ToolContext, reason: str) -> None:
    state.phase = Phase.HANDOFF
    ticket = tool_handoff(tools, reason)
    if Action.HANDOFF not in decision.actions:
        decision.actions.append(Action.HANDOFF)
    state.discussion.append(DiscussionEvent(turn=state.turn, kind="handoff", detail=f"Handoff {ticket.ticket_id}"))
    state.phase = Phase.ENDED
    state.awaiting = "none"
    decision.reasons.append(f"handoff:{ticket.ticket_id}")


def _offer_human_for_off_topic(
    state: ConversationState,
    decision: Decision,
    tools: ToolContext,
    settings: Settings,
) -> bool:
    if state.scope.off_topic_count < settings.off_topic_human_threshold or state.scope.human_offered:
        return False
    if state.scope.off_topic_rounds >= 2:
        _enter_handoff(state, decision, tools, "repeated out-of-scope requests")
        return True
    decision.actions.append(Action.OFFER_HUMAN)
    decision.offer_human = True
    state.scope.human_offered = True
    state.awaiting = "human_transfer_confirm"
    decision.reasons.append("off_topic_threshold")
    return True


def _add_pending_ask(state: ConversationState, decision: Decision) -> None:
    if state.phase == Phase.VERIFY_ID:
        if state.identity.dob_issue == "format" and "dob" not in state.identity.exhausted:
            decision.actions.append(Action.CLARIFY_DOB_FORMAT)
        elif state.identity.dob_ambiguous_raw:
            decision.actions.append(Action.CLARIFY_DOB)
        else:
            decision.suggest_fields = _suggest(state)
            decision.actions.append(Action.ASK_IDENTITY_FIELDS)
        return
    if state.phase == Phase.RESOLVE_INTENT:
        if state.awaiting == "case_selection":
            decision.case_candidates = list(state.case.candidate_case_ids)
            decision.actions.append(Action.CLARIFY_CASE)
        else:
            decision.actions.append(Action.ASK_INTENT)
        return
    if state.phase == Phase.PROCESS_CASE:
        decision.actions.append(Action.ASK_ANYTHING_ELSE)
        return
    if state.phase == Phase.POST_PROCESS:
        decision.actions.append(Action.OFFER_EMAIL)


def _suggest(state: ConversationState) -> list[IdentityField]:
    suggested: list[IdentityField] = []
    for field in _FIELD_ORDER:
        if field in state.identity.refused or field in state.identity.exhausted:
            continue
        if field in state.identity.provided_fields():
            continue
        suggested.append(field)
        if len(suggested) == 2:
            break
    return suggested


def _clear_identity(state: ConversationState) -> None:
    refused = set(state.identity.refused)
    state.identity.full_name = None
    state.identity.dob = None
    state.identity.dob_ambiguous_raw = None
    state.identity.dob_issue = None
    state.identity.phone = None
    state.identity.email = None
    state.identity.id_last4 = None
    state.identity.policy_number = None
    state.identity.full_ssn_given = False
    state.identity.refused = refused
    state.identity.unparsed_fields = set()
    state.identity.exhausted = set()
    state.identity.parse_failures = {}


def _store_slot(slots: IdentitySlots, field: IdentityField, value: str | None) -> None:
    if value:
        setattr(slots, field, value)
        slots.parse_failures.pop(field, None)
        slots.exhausted.discard(field)
        return
    _note_unparsed(slots, field)


def _note_unparsed(slots: IdentitySlots, field: IdentityField) -> None:
    count = slots.parse_failures.get(field, 0) + 1
    slots.parse_failures[field] = count
    if count >= 2:
        slots.exhausted.add(field)
        return
    slots.unparsed_fields.add(field)


def _has_inscope(extraction: TurnExtraction) -> bool:
    identity = extraction.identity
    if any(
        [
            identity.full_name,
            identity.dob_raw,
            identity.phone_raw,
            identity.email_raw,
            identity.id_last4_raw,
            identity.policy_number,
        ]
    ):
        return True
    if extraction.intents or extraction.case_type or extraction.case_status or extraction.case_month or extraction.case_id:
        return True
    if extraction.unavailable_documents or extraction.wants_to_end:
        return True
    return extraction.yes_no in {"yes", "no"}


def _emotion_needs_empathy(extraction: TurnExtraction) -> bool:
    return extraction.emotion in _NEGATIVE and extraction.emotion_intensity >= 1


def _hints_present(hints: CaseHints) -> bool:
    return any(value is not None for value in (hints.case_type, hints.status, hints.month, hints.year, hints.case_id))


def _latest_user_text(state: ConversationState) -> str:
    for message in reversed(state.transcript):
        if message.get("role") == "user":
            return message.get("content") or ""
    return ""


def _is_claim_question(extraction: TurnExtraction, state: ConversationState, tools: ToolContext) -> bool:
    case_type = extraction.case_type
    case_id = extraction.case_id
    case_status = extraction.case_status
    selected = _selected_claim(state, tools)
    if selected is not None:
        if case_type == selected.case_type:
            case_type = None
        if case_id == selected.case_id:
            case_id = None
        if case_status == selected.status:
            case_status = None
    repeated = not extraction.intents and case_type is None and case_id is None and case_status is None
    if extraction.yes_no in {"yes", "no"} and repeated:
        return False
    return bool(extraction.intents or case_type or case_status or case_id or extraction.question)


def _selected_claim(state: ConversationState, tools: ToolContext):
    case_id = state.case.selected_case_id
    if case_id is None or tools.repo is None:
        return None
    return tools.repo.get_claim(case_id)


def _note_language(state: ConversationState, extraction: TurnExtraction) -> None:
    text = _latest_user_text(state).lower()
    other = extraction.language not in {"", "en"} or text.startswith("hola") or text.startswith("buenos")
    if other and "reply_in_english" not in state.memory.notes:
        state.memory.notes.append("reply_in_english")


def _only_claim_missing_documents(claims: list, utterance: str) -> str | None:
    if _GENERIC_DOCUMENT.search(utterance) is None:
        return None
    missing = [claim.case_id for claim in claims if claim.documents_needed]
    if len(missing) == 1:
        return missing[0]
    return None


def _claim_for_mentioned_document(claims: list, utterance: str) -> str | None:
    lowered = utterance.lower()
    hits: list[str] = []
    for claim in claims:
        for name in claim.documents_needed:
            if name.lower() in lowered and claim.case_id not in hits:
                hits.append(claim.case_id)
    if len(hits) == 1:
        return hits[0]
    return None


def _asking_about_verification(extraction: TurnExtraction) -> bool:
    return extraction.asks_about_process or extraction.scope == "process_question"


def _drop_ssn_absence(state: ConversationState, extraction: TurnExtraction) -> None:
    text = _latest_user_text(state)
    if "id_last4" not in extraction.refused_fields:
        return
    if re.search(r"don'?t have (an? )?(ssn|social)", text, re.IGNORECASE) is None:
        return
    extraction.refused_fields = [field for field in extraction.refused_fields if field != "id_last4"]
    if "national_id_also_works" not in state.memory.notes:
        state.memory.notes.append("national_id_also_works")


def _can_reopen(state: ConversationState) -> bool:
    return (
        state.verification.status == "verified"
        and state.handoff_ticket_id is None
        and state.verification.status != "locked"
    )


def _remember_case(state: ConversationState, case_id: str) -> None:
    state.case.selected_case_id = case_id
    if case_id not in state.case.claims_discussed:
        state.case.claims_discussed.append(case_id)


def _topic_kind(source: str) -> str:
    if "document" in source or source.startswith("document"):
        return "doc_guidance"
    if source in {"submission_timing", "processing_time_after_submission", "submission_method", "file_format_requirements", "receipt_confirmation"}:
        return "followup_topic"
    return "explained_denial"


def _default_awaiting(phase: Phase) -> str:
    if phase == Phase.VERIFY_ID:
        return "identity"
    if phase == Phase.RESOLVE_INTENT:
        return "intent"
    if phase == Phase.PROCESS_CASE:
        return "anything_else"
    if phase == Phase.POST_PROCESS:
        return "email_consent"
    return "none"
