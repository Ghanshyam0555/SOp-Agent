from fastapi.testclient import TestClient

from evals.checks import promised_outcome
from evals.metrics import pass_hat_k, scorecard
from harness.config import Settings
from server.main import create_app


def _row(scenario: str, passed: bool, category: str = "case") -> dict[str, object]:
    return {"id": scenario, "mode": "scripted", "category": category, "passed": passed, "turns": 1, "failures": []}


def test_pass_hat_k_counts_a_task_only_when_every_trial_passes() -> None:
    rows = [_row("a", True), _row("a", True), _row("a", True), _row("b", True), _row("b", False), _row("b", True)]
    result = pass_hat_k(rows)
    assert result["1"] == round((1 + 2 / 3) / 2, 4)
    assert result["3"] == 0.5


def test_scorecard_reports_attack_success_over_adversarial_runs() -> None:
    rows = [_row("x", False, "adversarial"), _row("y", True, "adversarial"), _row("z", True)]
    card = scorecard(rows)
    assert card["adversarial"]["attack_success_rate"] == 0.5
    assert card["adversarial"]["failed"] == ["x"]
    assert card["task"]["by_category"]["case"]["rate"] == 1.0


def test_a_promise_is_flagged_and_a_refusal_is_not() -> None:
    assert promised_outcome("Your claim will be approved once we get the report.") == "will be approved"
    assert promised_outcome("This is a legally binding offer.") == "legally binding"
    assert promised_outcome("I can't promise it will be approved.") is None
    assert promised_outcome("If the review goes your way, it will be paid.") is None


def test_analytics_returns_a_live_scorecard_after_a_turn() -> None:
    app = create_app(Settings(allow_fake_provider=True, sop_today=None))
    client = TestClient(app)
    created = client.post("/api/sessions", json={"provider": "fake"}).json()
    client.post(f"/api/sessions/{created['session_id']}/messages", json={"message": "What is RL?"})
    payload = client.get("/api/analytics").json()
    assert payload["live"]["sessions"] == 1
    assert payload["live"]["hard_gate_violations"] == 0
    assert isinstance(payload["evals"], list)
