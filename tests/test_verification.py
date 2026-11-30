from datetime import date

from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.state import IdentitySlots
from apps.insurance_claims.verification import verify_identity


def test_margaret_demo_verifies_p9() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="4472",
        policy_number="pol 9921",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P9"
    assert set(result.matched_fields) == {"full_name", "dob", "id_last4"}
    assert "policy_number" not in result.matched_fields


def test_a_wrong_extra_email_does_not_block_three_matches() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="4472",
        email="not-margaret@email.com",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P9"


def test_two_fields_are_insufficient() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(full_name="Margaret Chen", dob=date(1985, 3, 15))
    result = verify_identity(slots, data.directory)
    assert result.outcome == "insufficient"
    assert result.needed_more == 1
    assert result.party_id is None
    assert result.matched_fields == []


def test_a_messy_policy_number_does_not_block_a_match() -> None:
    data = load_fixture_data()
    for policy in ("POL–9921", "policy number 9921", "not-a-number"):
        slots = IdentitySlots(
            full_name="Margaret Chen",
            dob=date(1985, 3, 15),
            id_last4="4472",
            policy_number=policy,
        )
        result = verify_identity(slots, data.directory)
        assert result.outcome == "verified"
        assert result.party_id == "P9"
    wrong = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="4472",
        policy_number="POL-1044",
    )
    assert verify_identity(wrong, data.directory).outcome == "mismatch"


def test_policy_number_alone_does_not_count_as_pii() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        policy_number="POL-9921",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "insufficient"
    assert result.needed_more == 1


def test_margaret_name_dob_and_yawen_phone_mismatch() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        phone="650-521-2830",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "mismatch"
    assert result.party_id is None
    assert result.matched_fields == []


def test_three_matches_discard_contradicting_phone() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="4472",
        phone="16505212830",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P9"
    assert result.contradicted_field_count == 1
    assert slots.phone is None
    assert set(result.matched_fields) == {"full_name", "dob", "id_last4"}


def test_yaven_alias_verifies_p13() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Yaven Li",
        dob=date(1989, 12, 3),
        email="yawen.li@example.com",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P13"


def test_name_spacing_verifies() -> None:
    data = load_fixture_data()
    yawen = IdentitySlots(
        full_name="Yawen Li",
        dob=date(1989, 12, 3),
        phone="(650) 521-2830",
    )
    assert verify_identity(yawen, data.directory).party_id == "P13"

    tian = IdentitySlots(
        full_name="Tian Ma",
        dob=date(1964, 9, 10),
        id_last4="6688",
    )
    assert verify_identity(tian, data.directory).party_id == "P12"


def test_ma_tian_national_id() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Ma Tian",
        dob=date(1964, 9, 10),
        id_last4="6688",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P12"
    assert "id_last4" in result.matched_fields


def test_wrong_policy_number_blocks() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="4472",
        policy_number="POL-1044",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "mismatch"
    assert result.party_id is None
    assert result.matched_fields == []


def test_full_ssn_is_reduced_to_last4() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob=date(1985, 3, 15),
        id_last4="123-45-4472",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "verified"
    assert result.party_id == "P9"
    assert slots.id_last4 == "4472"
    assert slots.full_ssn_given is True
    assert "123454472" not in (slots.id_last4 or "")


def test_ambiguous_dob_does_not_verify() -> None:
    data = load_fixture_data()
    slots = IdentitySlots(
        full_name="Margaret Chen",
        dob_ambiguous_raw="04/05/1990",
        phone="650-521-2836",
        email="margaret@email.com",
    )
    result = verify_identity(slots, data.directory)
    assert result.outcome == "ambiguous_dob"
    assert result.party_id is None


def test_scoped_repository_hides_other_parties() -> None:
    data = load_fixture_data()
    ava = data.repository_for("P7")
    assert ava.list_claims() == []
    assert ava.get_claim("CL-2048") is None

    margaret = data.repository_for("P9")
    assert {claim.case_id for claim in margaret.list_claims()} == {
        "CL-2048",
        "CL-2011",
        "CL-1899",
        "CL-2102",
    }
    assert margaret.get_claim("CL-3001") is None
    assert margaret.get_claim("CL-2048") is not None
