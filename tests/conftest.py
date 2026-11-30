import pytest

from apps.insurance_claims.attempt_ledger import AttemptLedger


@pytest.fixture(autouse=True)
def _clear_attempt_ledger() -> None:
    AttemptLedger.reset()
