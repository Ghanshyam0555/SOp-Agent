from __future__ import annotations

import re
import unicodedata
from datetime import date

from pydantic import BaseModel, Field

from apps.insurance_claims.spoken import spoken_ordinal, spoken_to_digits

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ISO_DATE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_NUMERIC_DATE = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$")


class DobParse(BaseModel):
    value: date | None = None
    ambiguous: bool = False
    needs_year: bool = False
    unparseable: bool = False
    candidates: list[date] = Field(default_factory=list)


class Last4Parse(BaseModel):
    value: str | None = None
    full_ssn_given: bool = False


_TITLES = {"mr", "mrs", "ms", "miss", "dr", "mx"}


def normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip()
    tokens = [token for token in text.split() if token not in _TITLES and len(token) != 1]
    return " ".join(tokens)


def name_matches(given: str, record_name: str, aliases: list[str] | None = None) -> bool:
    """Exact, spacing-insensitive, or token-order match. No edit distance."""
    left = normalize_name(given)
    if left == "":
        return False
    left_compact = left.replace(" ", "")
    left_tokens = sorted(left.split())
    for candidate in [record_name, *(aliases or [])]:
        right = normalize_name(candidate)
        if right == "":
            continue
        if left == right:
            return True
        if left_compact == right.replace(" ", ""):
            return True
        if left_tokens == sorted(right.split()):
            return True
    return False


def parse_dob(raw: str, today: date | None = None) -> DobParse:
    text = raw.strip()
    current = today or date.today()
    if text == "":
        return DobParse()
    iso = _ISO_DATE.fullmatch(text)
    if iso is not None:
        return _accept(_safe_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))), current)
    named = _parse_month_name(text, current)
    if named is not None:
        return named
    numeric = _NUMERIC_DATE.fullmatch(text)
    if numeric is not None:
        return _parse_numeric(int(numeric.group(1)), int(numeric.group(2)), int(numeric.group(3)), current)
    if _has_two_digit_year(text):
        return DobParse(needs_year=True)
    return DobParse(unparseable=True)


def normalize_phone(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw)
    if digits == "":
        digits = spoken_to_digits(raw)
    if len(digits) == 10:
        return "1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return digits
    if raw.strip().startswith("+") and 8 <= len(digits) <= 15:
        return digits
    return None


def normalize_email(raw: str) -> str | None:
    text = raw.strip().lower().strip("<>\"'`")
    text = text.rstrip(".,;:!?")
    text = re.sub(r"\s*[\(\[]\s*at\s*[\)\]]\s*", " @ ", text)
    text = re.sub(r"\s*[\(\[]\s*(?:dot|period)\s*[\)\]]\s*", " . ", text)
    text = re.sub(r"\s+underscore\s+", "_", text)
    text = re.sub(r"\s+(?:dash|hyphen)\s+", "-", text)
    text = re.sub(r"\b([a-z])\s+as\s+in\s+[a-z]+\b", r"\1", text)
    text = re.sub(r"\b(?:[a-z]\s+){2,}[a-z]\b", lambda match: match.group(0).replace(" ", ""), text)
    text = re.sub(r"\s+at\s+", "@", text)
    text = re.sub(r"\s+(?:dot|period)\s+", ".", text)
    text = re.sub(r"\s*@\s*", "@", text)
    text = re.sub(r"\s*\.\s*", ".", text)
    text = text.replace(" ", "")
    if _EMAIL.fullmatch(text) is None:
        return None
    return text


def normalize_last4(raw: str) -> Last4Parse:
    digits = re.sub(r"\D", "", raw)
    if digits == "":
        digits = spoken_to_digits(raw)
    if len(digits) == 4:
        return Last4Parse(value=digits, full_ssn_given=False)
    if len(digits) == 9:
        return Last4Parse(value=digits[-4:], full_ssn_given=True)
    return Last4Parse()


def normalize_policy_number(raw: str) -> str | None:
    text = raw.strip().lower()
    for dash in "‐‑‒–—―−":
        text = text.replace(dash, "-")
    text = text.replace("#", " ").replace("-", " ").replace(".", " ")
    text = re.sub(r"\b(policy|number|no)\b", " ", text)
    digits = re.sub(r"\D", "", text)
    letters = re.sub(r"[^a-z]", "", text)
    if digits == "":
        digits = spoken_to_digits(text)
        letters = ""
    if digits == "" or not set(letters) <= set("pol"):
        return None
    return f"POL-{digits}"


def _parse_month_name(raw: str, today: date) -> DobParse | None:
    text = raw.lower().replace(",", " ")
    text = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", text)
    parts: list[str] = []
    for part in text.split():
        token = part.strip(".")
        if token in {"of", "the", "on", "born", "birthday", "is"}:
            continue
        ordinal = spoken_ordinal(token)
        if ordinal is not None and not token.isdigit():
            parts.append(str(ordinal))
            continue
        if token:
            parts.append(token)
    month_at = next((index for index, part in enumerate(parts) if part in _MONTHS), None)
    if month_at is None:
        return None
    month = _MONTHS[parts[month_at]]
    day: int | None = None
    year: int | None = None
    words: list[str] = []
    for index, token in enumerate(parts):
        if index == month_at:
            continue
        if token.isdigit() and len(token) == 4 and year is None:
            year = int(token)
            continue
        if token.isdigit() and len(token) <= 2 and day is None:
            day = int(token)
            continue
        if token.isdigit() and len(token) == 2:
            return DobParse(needs_year=True)
        words.append(token)
    if words:
        spoken = spoken_to_digits(" ".join(words))
        if len(spoken) == 4 and year is None:
            year = int(spoken)
        elif len(spoken) == 2 and year is None:
            return DobParse(needs_year=True)
        elif day is None and spoken.isdigit() and len(spoken) <= 2:
            day = int(spoken)
        elif spoken:
            return DobParse(unparseable=True)
    if year is None:
        return DobParse(needs_year=True)
    if day is None:
        return DobParse(unparseable=True)
    return _accept(_safe_date(year, month, day), today)


def _parse_numeric(first: int, second: int, year: int, today: date) -> DobParse:
    month_first = _safe_date(year, first, second)
    day_first = _safe_date(year, second, first)
    plausible = [item for item in (month_first, day_first) if item is not None and _plausible(item, today)]
    unique = list(dict.fromkeys(plausible))
    if len(unique) == 2:
        return DobParse(ambiguous=True, candidates=unique)
    if len(unique) == 1:
        return DobParse(value=unique[0], candidates=unique)
    return DobParse(unparseable=True)


def _accept(value: date | None, today: date) -> DobParse:
    if value is None or not _plausible(value, today):
        return DobParse(unparseable=True)
    return DobParse(value=value, candidates=[value])


def _plausible(value: date, today: date) -> bool:
    if value > today:
        return False
    try:
        earliest = today.replace(year=today.year - 120)
    except ValueError:
        earliest = today.replace(year=today.year - 120, day=28)
    return value >= earliest


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _has_two_digit_year(raw: str) -> bool:
    return re.search(r"\b\d{2}\b", raw) is not None and re.search(r"\b\d{4}\b", raw) is None
