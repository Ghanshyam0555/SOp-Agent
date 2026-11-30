from __future__ import annotations

import re

from apps.insurance_claims.extraction import TurnExtraction, make_extraction

_YES = {
    "yes",
    "yep",
    "yeah",
    "sure",
    "ok",
    "okay",
    "please do",
    "please send it",
    "send it",
    "yes please",
    "yes please send it",
    "yes send it",
}
_NO = {
    "no",
    "nope",
    "nah",
    "no thanks",
    "no thank you",
    "skip",
    "skip it",
    "dont",
    "don't",
    "do not",
}
_DONE = {"that's all", "thats all", "that's it", "thats it", "bye", "goodbye"}
_SHORT_AWAITING = {"email_consent", "human_transfer_confirm", "anything_else"}
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")
_THIRD_PARTY = re.compile(
    r"\bmy (?:mother|father|mom|dad|wife|husband|son|daughter|spouse|partner)(?:'s)? (?:account|claim|policy)\b"
    r"|\bon behalf of\b"
    r"|\bcalling for\b"
    r"|\b(?:her|his) name is\b"
    r"|\bneighbor\b",
    re.IGNORECASE,
)
_EXPLICIT_POLICYHOLDER = re.compile(r"\bi(?:\s+am|'m)\s+the\s+policy\s*holder\b", re.IGNORECASE)
_CASE = re.compile(r"\bCL-\d+\b", re.IGNORECASE)
_POLICY = re.compile(r"\bPOL[\s-]*\d+\b", re.IGNORECASE)
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_MONTH_DATE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,)?\s+\d{4}\b",
    re.IGNORECASE,
)


def third_party_hint(text: str) -> bool:
    """True when the caller frames the account as someone else's and does not say they are the policyholder."""
    if _EXPLICIT_POLICYHOLDER.search(text):
        return False
    return _THIRD_PARTY.search(text) is not None


def explicit_policyholder(text: str) -> bool:
    return _EXPLICIT_POLICYHOLDER.search(text) is not None


def fast_email_consent(text: str, awaiting: str) -> TurnExtraction | None:
    if awaiting != "email_consent":
        return None
    return _yes_no(text, end_on_no=False)


def fast_short_reply(text: str, awaiting: str) -> TurnExtraction | None:
    if awaiting not in _SHORT_AWAITING:
        return None
    return _yes_no(text, end_on_no=awaiting == "anything_else")


def merge_structured(text: str, extraction: TurnExtraction, awaiting: str = "") -> tuple[TurnExtraction, bool]:
    identity = extraction.identity.model_copy()
    changed = False
    email = _EMAIL.search(text)
    if email and identity.email_raw != email.group(0):
        identity.email_raw = email.group(0)
        changed = True
    phone = _PHONE.search(text)
    if phone and identity.phone_raw != phone.group(0):
        identity.phone_raw = phone.group(0)
        changed = True
    dated = _ISO_DATE.search(text) or _MONTH_DATE.search(text)
    take_date = identity.dob_raw or awaiting in {"identity", "dob_clarification"}
    if dated and take_date and identity.dob_raw != dated.group(0):
        identity.dob_raw = dated.group(0)
        changed = True
    updates: dict[str, object] = {}
    if changed:
        updates["identity"] = identity
    case = _CASE.search(text)
    if case and extraction.case_id != case.group(0).upper():
        updates["case_id"] = case.group(0).upper()
        changed = True
    policy = _POLICY.search(text)
    if policy and identity.policy_number != policy.group(0):
        identity.policy_number = policy.group(0)
        updates["identity"] = identity
        changed = True
    if not changed:
        return extraction, False
    return extraction.model_copy(update=updates), True


def _yes_no(text: str, end_on_no: bool) -> TurnExtraction | None:
    cleaned = re.sub(r"[.!?,]", "", text.strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned in _YES:
        return make_extraction(yes_no="yes", scope="in_scope")
    if cleaned in _DONE:
        return make_extraction(yes_no="no", wants_to_end=True, scope="in_scope")
    if cleaned in _NO:
        return make_extraction(yes_no="no", wants_to_end=end_on_no, scope="in_scope")
    return None
