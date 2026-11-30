from datetime import date

from apps.insurance_claims.normalize import (
    name_matches,
    normalize_email,
    normalize_last4,
    normalize_name,
    normalize_phone,
    normalize_policy_number,
    parse_dob,
)


def test_honorifics_and_middle_initials_are_dropped() -> None:
    from apps.insurance_claims.normalize import name_matches

    assert name_matches("Mrs. Margaret J. Chen", "Margaret Chen")
    assert name_matches("Dr. Ya Wen Li", "Ya Wen Li")


def test_normalize_name_strips_case_and_punctuation() -> None:
    assert normalize_name("  Margaret   Chen! ") == "margaret chen"


def test_name_spacing_and_order_and_alias() -> None:
    assert name_matches("Yawen Li", "Ya Wen Li", [])
    assert name_matches("Tian Ma", "Ma Tian", [])
    assert name_matches("Yaven Li", "Ya Wen Li", ["Yaven Li"])
    assert name_matches("ya wen li", "Ya Wen Li", [])


def test_name_match_is_not_fuzzy() -> None:
    assert not name_matches("Margret Chen", "Margaret Chen", [])
    assert not name_matches("Margaret", "Margaret Chen", [])
    assert not name_matches("Ya Wen Li", "Margaret Chen", ["Yaven Li"])


def test_dob_unambiguous_formats() -> None:
    march_15 = date(1985, 3, 15)
    assert parse_dob("1985-03-15").value == march_15
    assert parse_dob("1985/03/15").value == march_15
    assert parse_dob("March 15, 1985").value == march_15
    assert parse_dob("15 March 1985").value == march_15
    assert parse_dob("Mar 15 1985").value == march_15
    assert parse_dob("03/15/1985").ambiguous is False
    assert parse_dob("03/15/1985").value == march_15
    assert parse_dob("15-03-1985").value == march_15
    assert parse_dob("05/05/1985").value == date(1985, 5, 5)
    assert parse_dob("05/05/1985").ambiguous is False


def test_dob_numeric_ambiguity() -> None:
    parsed = parse_dob("03/04/1985")
    assert parsed.ambiguous is True
    assert parsed.value is None
    assert set(parsed.candidates) == {date(1985, 3, 4), date(1985, 4, 3)}

    april_or_may = parse_dob("04/05/1990")
    assert april_or_may.ambiguous is True
    assert set(april_or_may.candidates) == {date(1990, 4, 5), date(1990, 5, 4)}


def test_two_digit_year_is_not_guessed() -> None:
    parsed = parse_dob("Mar 15 85")
    assert parsed.value is None
    assert parsed.needs_year is True
    assert parsed.ambiguous is False
    assert parsed.candidates == []
    assert parse_dob("3/15/85").needs_year is True


def test_ordinal_and_spoken_dates() -> None:
    today = date(2026, 10, 15)
    march_15 = date(1985, 3, 15)
    for raw in (
        "15th of March 1985",
        "the fifteenth of March, 1985",
        "Mar. 15, 1985",
        "March 15th, 1985",
        "15 Mar 1985",
        "1985/03/15",
        "March fifteenth nineteen eighty-five",
    ):
        assert parse_dob(raw, today).value == march_15
    assert parse_dob("03/04/1990", today).ambiguous is True
    assert parse_dob("2030-01-01", today).unparseable is True
    assert parse_dob("2030-01-01", today).value is None


def test_phone_formats() -> None:
    assert normalize_phone("650-521-2836") == "16505212836"
    assert normalize_phone("(650) 521 2836") == "16505212836"
    assert normalize_phone("+1 650 521 2836") == "16505212836"
    assert normalize_phone("16505212836") == "16505212836"
    assert normalize_phone("123") is None
    assert normalize_phone("65052128360") is None


def test_spoken_email() -> None:
    assert normalize_email("Margaret@Email.com") == "margaret@email.com"
    assert normalize_email("margaret at email dot com") == "margaret@email.com"
    assert normalize_email("yawen dot li at gmail dot com") == "yawen.li@gmail.com"
    assert normalize_email("not an email") is None


def test_last4_and_full_ssn() -> None:
    four = normalize_last4("4472")
    assert four.value == "4472"
    assert four.full_ssn_given is False

    dashed = normalize_last4("123-45-4472")
    assert dashed.value == "4472"
    assert dashed.full_ssn_given is True

    assert normalize_last4("447").value is None
    assert normalize_last4("12345678901").value is None


def test_policy_number() -> None:
    assert normalize_policy_number("pol 9921") == "POL-9921"
    assert normalize_policy_number("POL-9921") == "POL-9921"
    assert normalize_policy_number("pol-9921") == "POL-9921"
    assert normalize_policy_number("POL–9921") == "POL-9921"
    assert normalize_policy_number("policy number 9921") == "POL-9921"
    assert normalize_policy_number("P-O-L 9921") == "POL-9921"
    assert normalize_policy_number("9921") == "POL-9921"
    assert normalize_policy_number("nine nine two one") == "POL-9921"
    assert normalize_policy_number("not a policy") is None
