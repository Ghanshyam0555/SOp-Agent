from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from apps.insurance_claims.data import Policyholder, PolicyholderDirectory
from apps.insurance_claims.normalize import (
    name_matches,
    normalize_email,
    normalize_last4,
    normalize_name,
    normalize_phone,
    normalize_policy_number,
)
from apps.insurance_claims.state import IdentityField, IdentitySlots

Outcome = Literal["verified", "insufficient", "mismatch", "ambiguous_dob"]


class VerificationResult(BaseModel):
    outcome: Outcome
    party_id: str | None = None
    matched_fields: list[IdentityField] = Field(default_factory=list)
    needed_more: int = 0
    contradicted_field_count: int = 0
    email_on_file: str | None = None


def verify_identity(slots: IdentitySlots, directory: PolicyholderDirectory) -> VerificationResult:
    canonicalize_identity(slots)
    if slots.dob_ambiguous_raw:
        return VerificationResult(
            outcome="ambiguous_dob",
            needed_more=max(0, 3 - len(slots.provided_fields())),
        )

    provided = slots.provided_fields()
    if len(provided) < 3:
        return VerificationResult(outcome="insufficient", needed_more=3 - len(provided))

    winners: list[tuple[Policyholder, list[IdentityField], list[IdentityField]]] = []
    for record in directory.all():
        matches, mismatches, policy_conflict = _compare(slots, record)
        if policy_conflict:
            continue
        if len(matches) >= 3:
            winners.append((record, matches, mismatches))

    if len(winners) != 1:
        return VerificationResult(outcome="mismatch")

    record, matches, mismatches = winners[0]
    for field in mismatches:
        setattr(slots, field, None)
    return VerificationResult(
        outcome="verified",
        party_id=record.party_id,
        matched_fields=matches,
        contradicted_field_count=len(mismatches),
        email_on_file=record.email,
    )


def candidate_party_id(slots: IdentitySlots, directory: PolicyholderDirectory) -> str | None:
    """The one party the supplied fields point at, even when another field contradicts them."""
    canonicalize_identity(slots)
    ranked: list[tuple[int, str]] = []
    for record in directory.all():
        matches, _mismatches, _policy_conflict = _compare(slots, record)
        if len(matches) < 2:
            continue
        ranked.append((len(matches), record.party_id))
    if not ranked:
        return None
    best = max(score for score, _party in ranked)
    leaders = [party for score, party in ranked if score == best]
    if len(leaders) != 1:
        return None
    return leaders[0]


def canonicalize_identity(slots: IdentitySlots) -> None:
    if slots.full_name is not None:
        normalized = normalize_name(slots.full_name)
        slots.full_name = normalized or None
    if slots.phone is not None:
        slots.phone = normalize_phone(slots.phone)
    if slots.email is not None:
        slots.email = normalize_email(slots.email)
    if slots.id_last4 is not None:
        parsed = normalize_last4(slots.id_last4)
        slots.id_last4 = parsed.value
        if parsed.full_ssn_given:
            slots.full_ssn_given = True
    if slots.policy_number is not None:
        normalized = normalize_policy_number(slots.policy_number)
        slots.policy_number_unparsed = normalized is None
        slots.policy_number = normalized
    else:
        slots.policy_number_unparsed = False


def _compare(
    slots: IdentitySlots,
    record: Policyholder,
) -> tuple[list[IdentityField], list[IdentityField], bool]:
    matches: list[IdentityField] = []
    mismatches: list[IdentityField] = []

    if slots.full_name:
        _mark("full_name", name_matches(slots.full_name, record.name, record.name_aliases), matches, mismatches)
    if slots.dob is not None:
        _mark("dob", slots.dob == record.dob, matches, mismatches)
    if slots.phone:
        _mark("phone", _phone_matches(slots.phone, record), matches, mismatches)
    if slots.email:
        _mark("email", _email_matches(slots.email, record), matches, mismatches)
    if slots.id_last4:
        _mark("id_last4", slots.id_last4 == record.id_last4, matches, mismatches)

    policy_conflict = slots.policy_number is not None and slots.policy_number != record.policy_number
    return matches, mismatches, policy_conflict


def _mark(
    field: IdentityField,
    matched: bool,
    matches: list[IdentityField],
    mismatches: list[IdentityField],
) -> None:
    if matched:
        matches.append(field)
    else:
        mismatches.append(field)


def _phone_matches(phone: str, record: Policyholder) -> bool:
    options = [record.phone, *record.phone_aliases]
    return any(normalize_phone(option) == phone for option in options)


def _email_matches(email: str, record: Policyholder) -> bool:
    options = [record.email, *record.email_aliases]
    return any(normalize_email(option) == email for option in options)
