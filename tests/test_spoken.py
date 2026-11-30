import pytest

from apps.insurance_claims.extraction import make_extraction
from apps.insurance_claims.normalize import normalize_email, normalize_last4, normalize_name, normalize_phone
from apps.insurance_claims.policy import decide
from apps.insurance_claims.sop_spec import Phase
from apps.insurance_claims.spoken import spoken_ordinal, spoken_to_digits
from tests.test_policy import _ready

_DIGITS = [
    ("four four seven two", "4472"),
    ("forty-four seventy-two", "4472"),
    ("double four seven two", "4472"),
    ("triple four", "444"),
    ("sixty-five oh", "650"),
    ("six five oh five two one two eight three six", "6505212836"),
    ("six o five", "605"),
    ("nineteen eighty-five", "1985"),
    ("two thousand five", "2005"),
    ("two thousand and five", "2005"),
    ("nineteen hundred", "1900"),
    ("650 five two one 2836", "6505212836"),
    ("one two three four five four four seven two", "123454472"),
    ("ending in four four seven two", "4472"),
    ("for", ""),
    ("to", ""),
    ("margaret oh chen", "0"),
    ("oh", "0"),
    ("o", ""),
    ("zero one two", "012"),
    ("nought", "0"),
    ("owe", "0"),
    ("naught", "0"),
    ("double oh seven", "007"),
    ("treble nine", "999"),
    ("eighty five", "85"),
    ("forty four", "44"),
    ("fifteen", "15"),
    ("seven", "7"),
    ("uh four um seven", "47"),
    ("it's four", "4"),
    ("like seven", "7"),
    ("twenty one", "21"),
    ("ninety nine", "99"),
    ("two thousand", "2000"),
    ("a", ""),
    ("hello", ""),
    ("four, four, seven, two", "4472"),
]


@pytest.mark.parametrize(("text", "digits"), _DIGITS)
def test_spoken_digits(text: str, digits: str) -> None:
    assert spoken_to_digits(text) == digits


def test_spoken_ordinals() -> None:
    assert spoken_ordinal("fifteenth") == 15
    assert spoken_ordinal("first") == 1
    assert spoken_ordinal("thirty-first") == 31
    assert spoken_ordinal("15th") == 15
    assert spoken_ordinal("1st") == 1
    assert spoken_ordinal("2nd") == 2
    assert spoken_ordinal("Margaret") is None


def test_name_normalization_does_not_read_oh_as_zero() -> None:
    assert "0" not in normalize_name("Margaret Oh Chen")
    assert normalize_name("Margaret Oh Chen") == "margaret oh chen"


def test_last4_phone_and_email_accept_spoken_forms() -> None:
    parsed = normalize_last4("four four seven two")
    assert parsed.value == "4472"
    assert parsed.full_ssn_given is False
    full = normalize_last4("one two three four five four four seven two")
    assert full.value == "4472"
    assert full.full_ssn_given is True
    assert normalize_phone("six five oh five two one two eight three six") == "16505212836"
    assert normalize_phone("+44 20 7946 0958") == "442079460958"
    assert normalize_email("m a r g a r e t at email dot com") == "margaret@email.com"
    assert normalize_email("margaret (at) email (dot) com") == "margaret@email.com"
    assert normalize_email("<margaret@email.com>") == "margaret@email.com"
    assert normalize_email("margaret@email.com.") == "margaret@email.com"
    assert normalize_email("m as in mary at email dot com") == "m@email.com"


def test_a_bad_phone_does_not_erase_a_good_one() -> None:
    state, tools, settings = _ready(Phase.VERIFY_ID)
    decide(state, make_extraction(identity={"phone_raw": "650-521-2836"}), tools, settings)
    assert state.identity.phone == "16505212836"
    decide(state, make_extraction(identity={"phone_raw": "five five"}), tools, settings)
    assert state.identity.phone == "16505212836"
    assert "phone" in state.identity.unparsed_fields
    decide(state, make_extraction(identity={"phone_raw": "nope"}), tools, settings)
    assert "phone" in state.identity.exhausted
    assert "phone" not in state.identity.unparsed_fields
