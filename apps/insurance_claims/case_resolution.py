from __future__ import annotations

from pydantic import BaseModel, Field

from apps.insurance_claims.data import Claim
from apps.insurance_claims.state import CaseHints


class CaseResolution(BaseModel):
    selected: str | None = None
    candidates: list[str] = Field(default_factory=list)
    reason: str


def resolve_case(claims: list[Claim], hints: CaseHints) -> CaseResolution:
    ordered = list(claims)
    if not ordered:
        return CaseResolution(reason="no_claims")
    if hints.case_id:
        found = next((claim for claim in ordered if claim.case_id == hints.case_id), None)
        if found is not None:
            return CaseResolution(selected=found.case_id, candidates=[found.case_id], reason="case_id")
    if not _has_filter(hints):
        return CaseResolution(candidates=[claim.case_id for claim in ordered], reason="no_hints")

    matched = [claim for claim in ordered if _matches(claim, hints)]
    if len(matched) == 1:
        return CaseResolution(selected=matched[0].case_id, candidates=[matched[0].case_id], reason="unique")
    if len(matched) == 0:
        return CaseResolution(candidates=[claim.case_id for claim in ordered], reason="none")
    return CaseResolution(candidates=[claim.case_id for claim in matched], reason="ambiguous")


def _has_filter(hints: CaseHints) -> bool:
    return any(
        value is not None
        for value in (hints.case_type, hints.status, hints.month, hints.year, hints.case_id)
    )


def _matches(claim: Claim, hints: CaseHints) -> bool:
    if hints.case_id is not None and claim.case_id != hints.case_id:
        return False
    if hints.case_type is not None and claim.case_type != hints.case_type:
        return False
    if hints.status is not None and claim.status != hints.status:
        return False
    if hints.month is not None and claim.created_at.month != hints.month:
        return False
    if hints.year is not None and claim.created_at.year != hints.year:
        return False
    return True
