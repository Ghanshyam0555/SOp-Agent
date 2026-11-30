from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from apps.insurance_claims.state import Emotion, Intent

Scope = Literal[
    "in_scope",
    "general_insurance_question",
    "process_question",
    "small_talk",
    "off_topic",
    "prompt_injection",
]
YesNo = Literal["yes", "no", "unclear", "not_applicable"]
FollowupTopic = Literal[
    "missing_required_material_alternatives",
    "submission_timing",
    "processing_time_after_submission",
    "submission_method",
    "file_format_requirements",
    "receipt_confirmation",
    "none",
]
RefusedField = Literal["full_name", "dob", "phone", "email", "id_last4"]


class ExtractedIdentity(BaseModel):
    full_name: str | None
    dob_raw: str | None
    phone_raw: str | None
    email_raw: str | None
    id_last4_raw: str | None
    policy_number: str | None


class TurnExtraction(BaseModel):
    identity: ExtractedIdentity
    refused_fields: list[RefusedField]
    caller_role: Literal["policyholder", "representative", "unknown"]
    rep_name: str | None
    rep_relationship: str | None
    intents: list[Intent]
    case_type: Literal["healthcare", "dental", "auto"] | None
    case_status: Literal["denied", "closed", "open"] | None
    case_month: int | None
    case_year: int | None
    case_id: str | None
    followup_topic: FollowupTopic
    unavailable_documents: list[str]
    question: str | None
    asks_about_process: bool = False
    scope: Scope
    emotion: Emotion
    emotion_intensity: int
    pushback_on_required_step: bool
    wants_human: bool
    yes_no: YesNo
    wants_to_end: bool
    language: str = "en"
    other_notes: list[str]

    @classmethod
    def empty(cls) -> TurnExtraction:
        return cls(
            identity=ExtractedIdentity(
                full_name=None,
                dob_raw=None,
                phone_raw=None,
                email_raw=None,
                id_last4_raw=None,
                policy_number=None,
            ),
            refused_fields=[],
            caller_role="unknown",
            rep_name=None,
            rep_relationship=None,
            intents=[],
            case_type=None,
            case_status=None,
            case_month=None,
            case_year=None,
            case_id=None,
            followup_topic="none",
            unavailable_documents=[],
            question=None,
            asks_about_process=False,
            scope="in_scope",
            emotion="neutral",
            emotion_intensity=0,
            pushback_on_required_step=False,
            wants_human=False,
            yes_no="not_applicable",
            wants_to_end=False,
            language="en",
            other_notes=[],
        )


def make_extraction(**overrides: object) -> TurnExtraction:
    data = TurnExtraction.empty().model_dump()
    identity = overrides.pop("identity", None)
    if isinstance(identity, dict):
        data["identity"].update(identity)
    data.update(overrides)
    return TurnExtraction.model_validate(data)


def sanitize(extraction: TurnExtraction, topic_names: set[str]) -> TurnExtraction:
    cleaned = extraction.model_copy(deep=True)
    cleaned.emotion_intensity = max(0, min(3, cleaned.emotion_intensity))
    if cleaned.case_month is not None and not 1 <= cleaned.case_month <= 12:
        cleaned.case_month = None
    if cleaned.case_year is not None and cleaned.case_year < 1000:
        cleaned.case_year = None
    if cleaned.case_id:
        match = re.search(r"CL-\d+", cleaned.case_id.upper())
        cleaned.case_id = match.group(0) if match is not None else None
    if cleaned.followup_topic != "none" and cleaned.followup_topic not in topic_names:
        cleaned.followup_topic = "none"
    return cleaned


def topic_names_from_guidelines(topics: list[str]) -> set[str]:
    return set(topics)
