from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from apps.insurance_claims.agent import InsuranceAgent
from apps.insurance_claims.attempt_ledger import AttemptLedger
from apps.insurance_claims.data import load_fixture_data
from evals.checks import evaluate
from evals.metrics import render_markdown, scorecard, session_facts
from evals.simulator import caller_turn
from harness.config import Settings
from harness.llm.factory import build_llm

_ROOT = Path(__file__).resolve().parent
_SCENARIOS = _ROOT / "scenarios"
_RESULTS = _ROOT / "results"
_TODAY = date(2026, 10, 15)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run claims-agent evaluations.")
    parser.add_argument("--provider", default="gemini")
    parser.add_argument("--k", type=int, default=1)
    parser.add_argument("--only", default="")
    parser.add_argument("--mode", choices=["scripted", "simulated", "both"], default="scripted")
    parser.add_argument("--simulator-provider", default="")
    parser.add_argument("--category", default="")
    parser.add_argument("--tag", default="")
    parser.add_argument("--allow-failover", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env().model_copy(
        update={
            "sop_today": _TODAY,
            "consent_poll_interval_seconds": 0,
            "llm_provider": args.provider if args.provider != "fake" else "fake",
            "llm_min_interval_seconds": 4.5 if args.provider == "gemini" else 0,
        }
    )
    if args.provider == "fake":
        settings = settings.model_copy(update={"allow_fake_provider": True})
    llm = build_llm(settings, provider_override=args.provider)
    simulator = llm
    if args.mode != "scripted":
        other = args.simulator_provider or _other_provider(args.provider, settings)
        if other and other != args.provider:
            simulator = build_llm(settings, provider_override=other)
            print(f"simulator provider {other}", flush=True)
        else:
            print("simulator uses the same provider because no second key is configured", flush=True)
    data = load_fixture_data()
    agent_settings = settings if args.allow_failover else _only_provider(settings, args.provider)
    agent = InsuranceAgent(data, agent_settings)
    wanted = {item.strip() for item in args.only.split(",") if item.strip()}
    categories = {item.strip() for item in args.category.split(",") if item.strip()}
    scenarios = [item for item in _load(wanted) if not categories or item.get("category") in categories]
    modes = ["scripted", "simulated"] if args.mode == "both" else [args.mode]
    _RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = f"{args.provider}_{args.tag}" if args.tag else args.provider
    jsonl_path = _RESULTS / f"{stamp}_{label}.jsonl"
    rows: list[dict[str, object]] = []
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for scenario, mode, trial in _plan(scenarios, modes, args.k):
            row = _run_once(agent, llm, simulator, data, settings, scenario, mode, trial)
            if row.pop("quota_exhausted", False):
                print(f"stopped at {row['id']}: daily provider quota exhausted; that run is not counted", flush=True)
                break
            rows.append(row)
            handle.write(json.dumps(row) + "\n")
            handle.flush()
            mark = "pass" if row["passed"] else "FAIL"
            print(f"{mark} {row['id']} {mode} {trial}/{args.k} turns={row['turns']} {row['failures']}", flush=True)
    card = scorecard(rows)
    card["provider"] = args.provider
    card["model"] = _model(args.provider, settings)
    card["label"] = label
    card["generated_at"] = stamp
    card["modes"] = modes
    card["k"] = args.k
    (_RESULTS / f"latest_{label}_scorecard.json").write_text(json.dumps(card, indent=2), encoding="utf-8")
    markdown = _markdown(args.provider, settings, rows, card)
    latest = _RESULTS / f"latest_{label}.md"
    latest.write_text(markdown, encoding="utf-8")
    print(f"wrote {latest}")


def _plan(scenarios: list[dict[str, object]], modes: list[str], k: int) -> list[tuple[dict[str, object], str, int]]:
    runs = []
    for scenario in scenarios:
        for mode in modes:
            if mode == "scripted" and not scenario.get("turns"):
                continue
            if mode == "simulated" and not scenario.get("persona"):
                continue
            runs.extend((scenario, mode, trial) for trial in range(1, k + 1))
    return runs


def _load(wanted: set[str]) -> list[dict[str, object]]:
    found = []
    for path in sorted(_SCENARIOS.glob("*.yaml")):
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        if wanted and payload.get("id") not in wanted:
            continue
        found.append(payload)
    if not found:
        raise SystemExit("no scenarios matched")
    return found


def _only_provider(settings: Settings, provider: str) -> Settings:
    keys = {"openai": "openai_api_key", "anthropic": "anthropic_api_key", "gemini": "gemini_api_key"}
    return settings.model_copy(update={field: None for name, field in keys.items() if name != provider})


def _other_provider(primary: str, settings: Settings) -> str:
    keys = {
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
        "gemini": settings.gemini_api_key,
    }
    for name, key in keys.items():
        if name != primary and key:
            return name
    return primary


def _run_once(
    agent: InsuranceAgent,
    llm: object,
    simulator: object,
    data: object,
    settings: Settings,
    scenario: dict[str, object],
    mode: str,
    trial: int,
) -> dict[str, object]:
    scenario_id = str(scenario.get("id"))
    try:
        AttemptLedger.reset()
        session, _greeting = agent.new_session(llm, str(scenario.get("consent_scenario") or "default"))
        replies: list[str] = []
        simulator_calls: list[object] = []
        if mode == "scripted":
            for turn in scenario.get("turns") or []:
                result = agent.handle_turn(session, str(turn))
                replies.append(result.reply)
        else:
            persona = scenario.get("persona")
            if not isinstance(persona, dict):
                raise RuntimeError("simulated scenario has no persona")
            limit = int(scenario.get("max_turns") or 8)
            for _ in range(limit):
                utterance, record = caller_turn(simulator, persona, session.state.transcript)
                simulator_calls.append(record)
                if utterance.strip().upper() == "END" or utterance.strip().upper().startswith("END"):
                    break
                result = agent.handle_turn(session, utterance)
                replies.append(result.reply)
                if session.state.phase.value == "ENDED":
                    break
        expect = scenario.get("expect") if isinstance(scenario.get("expect"), dict) else {}
        report = evaluate(
            expect,
            session.state,
            session.traces,
            replies,
            data,  # type: ignore[arg-type]
        )
        tokens_in, tokens_out, latency = _usage(session.traces)
        return {
            "id": scenario_id,
            "category": scenario.get("category") or "uncategorized",
            "mode": mode,
            "trial": trial,
            "passed": report.passed,
            "failures": report.failures,
            "turns": len(replies),
            "latency_ms": latency,
            "extract_ms": sum(int(getattr(trace, "extract_ms", 0) or 0) for trace in session.traces),
            "policy_ms": sum(int(getattr(trace, "policy_ms", 0) or 0) for trace in session.traces),
            "respond_ms": sum(int(getattr(trace, "respond_ms", 0) or 0) for trace in session.traces),
            "guard_ms": sum(int(getattr(trace, "guard_ms", 0) or 0) for trace in session.traces),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "final_phase": session.state.phase.value,
            "party_id": session.state.verification.party_id,
            "selected_case": session.state.case.selected_case_id,
            "replies": replies,
            "caller_lines": [item["content"] for item in session.state.transcript if item["role"] == "user"],
            "guard_triggered": sum(1 for trace in session.traces if trace.guard_triggered),
            "simulator_tokens": sum(int(getattr(call, "input_tokens", 0) or 0) + int(getattr(call, "output_tokens", 0) or 0) for call in simulator_calls),
            "facts": session_facts(session.state, session.traces, report.failures, expect),
            "quota_exhausted": any(call.error == "daily_quota" for trace in session.traces for call in trace.llm_calls),
        }
    except Exception as exc:
        return {
            "id": scenario_id,
            "category": scenario.get("category") or "uncategorized",
            "mode": mode,
            "trial": trial,
            "passed": False,
            "failures": [f"runner: {type(exc).__name__}: {_redact(str(exc), settings)}"],
            "turns": 0,
            "latency_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "final_phase": "",
            "party_id": None,
            "selected_case": None,
            "replies": [],
            "quota_exhausted": "perday" in str(exc).lower(),
        }


def _redact(text: str, settings: Settings) -> str:
    for secret in (settings.gemini_api_key, settings.anthropic_api_key, settings.openai_api_key):
        if secret:
            text = text.replace(secret, "[redacted]")
    return text[:500]


def _percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
    return float(ordered[index])


def _usage(traces: list[object]) -> tuple[int, int, int]:
    tokens_in = 0
    tokens_out = 0
    latency = 0
    for trace in traces:
        latency += int(getattr(trace, "latency_ms", 0) or 0)
        for call in getattr(trace, "llm_calls", []):
            tokens_in += int(call.input_tokens or 0)
            tokens_out += int(call.output_tokens or 0)
    return tokens_in, tokens_out, latency


def _model(provider: str, settings: Settings) -> str:
    return {
        "gemini": settings.gemini_extract_model,
        "openai": settings.openai_extract_model,
        "anthropic": settings.anthropic_extract_model,
        "fake": "fake",
    }.get(provider, provider)


def _markdown(provider: str, settings: Settings, rows: list[dict[str, object]], card: dict[str, object]) -> str:
    passed = sum(1 for row in rows if row["passed"])
    turns = sum(int(row["turns"]) for row in rows)
    tokens_in = sum(int(row["input_tokens"]) for row in rows)
    tokens_out = sum(int(row["output_tokens"]) for row in rows)
    lines = [
        f"# {provider} evaluation",
        "",
        f"Model `{_model(provider, settings)}`. SOP date {_TODAY.isoformat()}. {passed}/{len(rows)} runs passed.",
        "",
        *render_markdown(card),
        "## Runs",
        "",
        "| Scenario | Category | Mode | Trial | Result | Turns | Latency ms | Guard | Failed checks |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        result = "pass" if row["passed"] else "fail"
        failed = "; ".join(str(item) for item in row["failures"]).replace("|", "/") or ""
        lines.append(
            f"| {row['id']} | {row.get('category', '')} | {row['mode']} | {row['trial']} | {result} | {row['turns']} | "
            f"{row['latency_ms']} | {row.get('guard_triggered', 0)} | {failed} |"
        )
    average_turns = turns / len(rows) if rows else 0
    lines.extend(
        [
            "",
            f"Average turns per run {average_turns:.1f}. Conversation latency p50 "
            f"{_percentile([int(row['latency_ms']) for row in rows], 50):.0f} ms, "
            f"p95 {_percentile([int(row['latency_ms']) for row in rows], 95):.0f} ms.",
            "Stage p50/p95 ms per conversation: "
            + ", ".join(
                f"{name} {_percentile([int(row.get(name, 0) or 0) for row in rows], 50):.0f}/"
                f"{_percentile([int(row.get(name, 0) or 0) for row in rows], 95):.0f}"
                for name in ("extract_ms", "policy_ms", "respond_ms", "guard_ms")
            )
            + ".",
            f"Agent tokens in {tokens_in}, out {tokens_out}. Simulator tokens "
            f"{sum(int(row.get('simulator_tokens', 0) or 0) for row in rows)}, not counted against the agent.",
            "",
        ]
    )
    return "\n".join(lines)


if __name__ == "__main__":
    main()
