from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

from apps.insurance_claims.normalize import normalize_policy_number

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"


class Policyholder(BaseModel):
    party_id: str
    name: str
    policy_number: str
    dob: date
    id_type: str
    id_last4: str
    phone: str
    email: str
    name_aliases: list[str] = Field(default_factory=list)
    phone_aliases: list[str] = Field(default_factory=list)
    email_aliases: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    case_id: str
    party_id: str
    case_type: Literal["healthcare", "dental", "auto"]
    created_at: date
    status: Literal["denied", "closed", "open"]
    summary: str
    denial_reason: str | None = None
    documents_needed: list[str] = Field(default_factory=list)
    appeal_deadline: date | None = None
    expected_reimbursement_amount: str
    allowed_max_amount: str
    net_pay: str
    net_fee: str


class Representative(BaseModel):
    rep_name: str
    relationship: str
    buyer_name: str
    buyer_party_id: str


class LocalizedText(BaseModel):
    en: str


class FollowupTopicSpec(BaseModel):
    topic: str
    intent_hints: list[str] = Field(default_factory=list)
    requires_documents: bool = False
    match_any: list[str] = Field(default_factory=list)
    en: str


class DocumentGuidelines(BaseModel):
    default_guidance: LocalizedText
    case_type_guidance: dict[str, LocalizedText]
    document_guidance: dict[str, LocalizedText]
    document_alternative_guidance: dict[str, LocalizedText]
    claim_followup_settings: dict[str, LocalizedText]
    claim_followup_guidance: list[FollowupTopicSpec]
    claim_followup_fallback: LocalizedText


class ConsentScenarioSpec(BaseModel):
    status_sequence: list[str]


class PolicyholderDirectory:
    """Lookup used only by verification. Not a claim-data API."""

    def __init__(self, people: list[Policyholder]) -> None:
        self._people = list(people)

    def all(self) -> list[Policyholder]:
        return list(self._people)

    def by_policy_number(self, policy_number: str) -> Policyholder | None:
        normalized = normalize_policy_number(policy_number) or policy_number.strip().upper()
        for person in self._people:
            if person.policy_number == normalized:
                return person
        return None


class PartyScopedRepository:
    """Claim reads for one verified party. Other parties' claims are not retained."""

    def __init__(self, party_id: str, claims: list[Claim]) -> None:
        self.party_id = party_id
        self._claims = [claim for claim in claims if claim.party_id == party_id]

    def list_claims(self) -> list[Claim]:
        return list(self._claims)

    def get_claim(self, case_id: str) -> Claim | None:
        for claim in self._claims:
            if claim.case_id == case_id:
                return claim
        return None


class FixtureData:
    def __init__(
        self,
        policyholders: list[Policyholder],
        claims: list[Claim],
        representatives: list[Representative],
        guidelines: DocumentGuidelines,
        consent: dict[str, ConsentScenarioSpec],
    ) -> None:
        self.policyholders = policyholders
        self.claims = claims
        self.representatives = representatives
        self.guidelines = guidelines
        self.consent = consent
        self.directory = PolicyholderDirectory(policyholders)

    def repository_for(self, party_id: str) -> PartyScopedRepository:
        return PartyScopedRepository(party_id, self.claims)


_CACHE: FixtureData | None = None


def load_fixture_data() -> FixtureData:
    global _CACHE
    if _CACHE is None:
        _CACHE = _read_fixtures()
    return _CACHE


def _read_fixtures() -> FixtureData:
    policyholders = TypeAdapter(list[Policyholder]).validate_python(_load_json("policyholders.json"))
    claims = TypeAdapter(list[Claim]).validate_python(_load_json("claims.json"))
    representatives = TypeAdapter(list[Representative]).validate_python(_load_json("representatives.json"))
    guidelines = DocumentGuidelines.model_validate(_load_json("required_document_guideline.json"))
    consent_raw = _load_json("consent_scenarios.json")
    consent = {name: ConsentScenarioSpec.model_validate(value) for name, value in consent_raw.items()}
    return FixtureData(policyholders, claims, representatives, guidelines, consent)


def _load_json(name: str) -> object:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
