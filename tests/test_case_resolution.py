from apps.insurance_claims.case_resolution import resolve_case
from apps.insurance_claims.data import load_fixture_data
from apps.insurance_claims.state import CaseHints


def _party_claims(party_id: str):
    return load_fixture_data().repository_for(party_id).list_claims()


def test_denied_healthcare_january_selects_cl_2048() -> None:
    hints = CaseHints(case_type="healthcare", status="denied", month=1)
    result = resolve_case(_party_claims("P9"), hints)
    assert result.selected == "CL-2048"


def test_healthcare_january_is_ambiguous() -> None:
    hints = CaseHints(case_type="healthcare", month=1)
    result = resolve_case(_party_claims("P9"), hints)
    assert result.selected is None
    assert result.candidates == ["CL-2048", "CL-2011"]


def test_ava_has_no_claims() -> None:
    result = resolve_case(_party_claims("P7"), CaseHints(case_type="healthcare", status="denied"))
    assert result.selected is None
    assert result.candidates == []
    assert result.reason == "no_claims"


def test_case_id_selects_directly() -> None:
    result = resolve_case(_party_claims("P9"), CaseHints(case_id="CL-2102"))
    assert result.selected == "CL-2102"


def test_switch_from_healthcare_denial_to_auto() -> None:
    claims = _party_claims("P9")
    denied = resolve_case(claims, CaseHints(case_type="healthcare", status="denied", month=1))
    auto = resolve_case(claims, CaseHints(case_type="auto"))
    assert denied.selected == "CL-2048"
    assert auto.selected == "CL-2102"


def test_no_hints_lists_every_claim() -> None:
    result = resolve_case(_party_claims("P9"), CaseHints())
    assert result.selected is None
    assert result.candidates == ["CL-2048", "CL-2011", "CL-1899", "CL-2102"]


def test_unknown_case_id_does_not_select_another_partys_claim() -> None:
    result = resolve_case(_party_claims("P9"), CaseHints(case_id="CL-3001"))
    assert result.selected is None
    assert "CL-3001" not in result.candidates
