from __future__ import annotations

import logging
import re

from pydantic import BaseModel

from apps.insurance_claims.data import Claim, DocumentGuidelines
from apps.insurance_claims.state import Intent

logger = logging.getLogger(__name__)

# Fixture intent_hints use a different vocabulary than the SOP intent enum.
INTENT_TO_FIXTURE_HINTS: dict[str, set[str]] = {
    "documents_needed": {"document_submission", "next_steps"},
    "submission_followup": {"document_submission", "next_steps", "status_inquiry"},
    "denial_reason": {"denial_question", "next_steps"},
    "claim_status": {"status_inquiry", "general_claim_question"},
    "appeal": {"denial_question", "next_steps"},
    "payment_amount": {"general_claim_question", "status_inquiry"},
    "list_claims": {"general_claim_question"},
    "unsupported_request": set(),
}

_EXHAUSTED = (
    "none of those",
    "no substitute",
    "can't get any",
    "cannot get any",
    "tried everything",
    "nothing else i can",
    "alternatives are exhausted",
    "no other option",
    "i don't have any",
    "i do not have any",
)


class GroundedSnippet(BaseModel):
    source: str
    text: str


def match_document_key(doc_name: str, keys: list[str]) -> str | None:
    normalized = doc_name.strip().lower()
    usable = [key for key in keys if key != "default"]
    for key in usable:
        if key.lower() == normalized:
            return key
    containing = [key for key in usable if normalized in key.lower()]
    if containing:
        return min(containing, key=len)
    doc_tokens = _tokens(normalized)
    best_score = 0.0
    best_key: str | None = None
    for key in usable:
        score = _jaccard(doc_tokens, _tokens(key))
        if score >= 0.5 and score > best_score:
            best_score = score
            best_key = key
    return best_key


def build_guidance(
    claim: Claim,
    question: str,
    intent: Intent | None,
    followup_topic: str | None,
    unavailable_documents: list[str],
    guidelines: DocumentGuidelines,
    utterance: str = "",
) -> list[GroundedSnippet]:
    snippets: list[GroundedSnippet] = []
    if intent == "documents_needed":
        snippets.append(GroundedSnippet(source="default_guidance", text=guidelines.default_guidance.en))
        case_guidance = guidelines.case_type_guidance.get(claim.case_type)
        if case_guidance is not None:
            snippets.append(GroundedSnippet(source=f"case_type:{claim.case_type}", text=case_guidance.en))
        for doc_name in claim.documents_needed:
            key = match_document_key(doc_name, list(guidelines.document_guidance))
            if key is None:
                continue
            snippets.append(GroundedSnippet(source=f"document:{key}", text=guidelines.document_guidance[key].en))

    topics, phrase_hit = _select_topics(utterance, question, intent, followup_topic, claim, guidelines)
    values = _template_values(claim, guidelines)
    for topic in topics:
        filled = fill_template(topic.en, values)
        if filled is None:
            continue
        snippets.append(GroundedSnippet(source=topic.topic, text=filled))

    if not topics and _question_is_followup(followup_topic, intent, phrase_hit):
        snippets.append(
            GroundedSnippet(source="claim_followup_fallback", text=guidelines.claim_followup_fallback.en)
        )

    snippets.extend(_alternative_snippets(unavailable_documents, question, guidelines))
    return snippets


def fill_template(template: str, values: dict[str, str]) -> str | None:
    keys = set(re.findall(r"{([^{}]+)}", template))
    if not keys <= set(values):
        logger.warning("dropped guidance snippet; unknown placeholder %s", sorted(keys - set(values)))
        return None
    return template.format_map(values)


def alternative_guidance(
    unavailable_documents: list[str],
    question: str,
    guidelines: DocumentGuidelines,
) -> list[GroundedSnippet]:
    return _alternative_snippets(unavailable_documents, question, guidelines)


def alternatives_exhausted(question: str) -> bool:
    text = question.lower()
    return any(phrase in text for phrase in _EXHAUSTED)


def _select_topics(
    utterance: str,
    question: str,
    intent: Intent | None,
    followup_topic: str | None,
    claim: Claim,
    guidelines: DocumentGuidelines,
) -> tuple[list, bool]:
    phrase_matches, phrase_hit = _rank_topics(utterance, intent, claim, guidelines)
    if not phrase_matches:
        phrase_matches, question_hit = _rank_topics(question, intent, claim, guidelines)
        phrase_hit = phrase_hit or question_hit
    if phrase_matches:
        return phrase_matches[:2], phrase_hit

    hint = followup_topic or "none"
    if hint != "none":
        for topic in guidelines.claim_followup_guidance:
            if topic.topic != hint:
                continue
            if topic.requires_documents and not claim.documents_needed:
                return [], phrase_hit
            hints = set(topic.intent_hints)
            if intent is not None and INTENT_TO_FIXTURE_HINTS.get(intent, set()) & hints:
                return [topic], phrase_hit
    return [], phrase_hit


def _rank_topics(question: str, intent: Intent | None, claim: Claim, guidelines: DocumentGuidelines) -> tuple[list, bool]:
    text = _match_text(question)
    if text == "":
        return [], False
    ranked: list[tuple[int, int, object]] = []
    phrase_hit = False
    mapped = INTENT_TO_FIXTURE_HINTS.get(intent or "", set())
    for topic in guidelines.claim_followup_guidance:
        phrases = list(dict.fromkeys(topic.match_any))
        best = 0
        for phrase in phrases:
            normalized = _match_text(phrase)
            if normalized and re.search(r"\b" + re.escape(normalized) + r"\b", text):
                best = max(best, len(normalized))
        if best == 0:
            continue
        phrase_hit = True
        if topic.requires_documents and not claim.documents_needed:
            continue
        bonus = 1 if mapped & set(topic.intent_hints) else 0
        ranked.append((best, bonus, topic))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [topic for _length, _bonus, topic in ranked], phrase_hit


def _match_text(value: str) -> str:
    text = value.lower().replace("’", "'").replace("‘", "'").replace("'", "")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _question_is_followup(followup_topic: str | None, intent: Intent | None, phrase_hit: bool) -> bool:
    if phrase_hit:
        return True
    if followup_topic not in (None, "none"):
        return True
    return intent == "submission_followup"


def _template_values(claim: Claim, guidelines: DocumentGuidelines) -> dict[str, str]:
    processing = guidelines.claim_followup_settings["average_processing_time_after_submission"].en
    return {
        "case_id": claim.case_id,
        "documents": human_document_list(claim.documents_needed),
        "average_processing_time_after_submission": processing,
    }


def human_document_list(documents: list[str]) -> str:
    labeled = [f"the {name}" for name in documents]
    if not labeled:
        return "the requested documents"
    if len(labeled) == 1:
        return labeled[0]
    if len(labeled) == 2:
        return f"{labeled[0]} and {labeled[1]}"
    return ", ".join(labeled[:-1]) + ", and " + labeled[-1]


def _alternative_snippets(
    unavailable: list[str],
    question: str,
    guidelines: DocumentGuidelines,
) -> list[GroundedSnippet]:
    if not unavailable:
        return []
    snippets: list[GroundedSnippet] = []
    used_default = False
    keys = list(guidelines.document_alternative_guidance)
    for doc_name in unavailable:
        key = match_document_key(doc_name, keys)
        if key is None:
            if used_default:
                continue
            used_default = True
            text = guidelines.document_alternative_guidance["default"].en
            snippets.append(GroundedSnippet(source="document_alternative:default", text=text))
            continue
        snippets.append(
            GroundedSnippet(
                source=f"document_alternative:{key}",
                text=guidelines.document_alternative_guidance[key].en,
            )
        )
    if alternatives_exhausted(question):
        text = guidelines.claim_followup_settings["human_review_after_document_alternatives_exhausted"].en
        snippets.append(GroundedSnippet(source="human_review_after_document_alternatives_exhausted", text=text))
    return snippets


def _tokens(value: str) -> set[str]:
    return {token for token in re.split(r"[^a-z0-9]+", value.lower()) if token}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)
