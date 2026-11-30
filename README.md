# SOP-guided claims support agent

Live demo: https://sop.rajatsavdekar.dev. Paste an API key, or leave the field blank to use the server key.

An insurance claims desk that follows a fixed workflow and still talks like a person. The model reads the caller's words and writes the reply. Python decides whether identity is verified, which phase the call is in, which tools may run, and which facts the reply is allowed to use.

Sessions live in process memory. Run one worker. Several workers would not share conversations. Use Redis or Postgres if more than one worker has to serve the same caller.

## 60-second quickstart

Claude Haiku is the demo default. OpenAI and Gemini work through the same API.

```bash
cp .env.example .env
# Set one of: ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY
# For this demo, set LLM_PROVIDER=anthropic
docker compose up --build
```

Open http://localhost:8000. You can paste a key in the UI instead of putting one in `.env`. `docker compose up` still starts when `.env` is missing.

The same image without Compose:

```bash
docker build -t sop-agent .
docker run -p 8000:8000 -e ANTHROPIC_API_KEY=sk-ant-... -e LLM_PROVIDER=anthropic sop-agent
```

Local, without Docker:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn server.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Offline, with no API key:

```bash
.venv/bin/python -m pytest -q
ALLOW_FAKE_PROVIDER=true .venv/bin/uvicorn server.main:app
```

`pytest` does not call a model. With `ALLOW_FAKE_PROVIDER=true`, choose the fake provider in the UI and the replies come from templates.

## API

Create a session, send a message, read the session back.

```bash
SID=$(curl -s -X POST localhost:8000/api/sessions -H 'content-type: application/json' \
  -d '{"provider":"openai","api_key":"sk-..."}' | python -c 'import sys,json;print(json.load(sys.stdin)["session_id"])')
curl -s -X POST localhost:8000/api/sessions/$SID/messages -H 'content-type: application/json' \
  -d '{"message":"I am Margaret Chen, DOB 1985-03-15, SSN last four 4472. Why was my January claim denied?"}'
curl -s localhost:8000/api/sessions/$SID
```

`GET /health` returns `{"status":"ok"}`. `GET /api/sop` returns the phase table. Swap `provider` for `anthropic` or `gemini` and pass that provider's key. A missing key returns 400 `missing_api_key`. A rejected key returns 401 `model_auth` and does not change the session.

## What happens on each turn

```mermaid
flowchart LR
  user[Caller message] --> extract[Extract typed JSON]
  extract --> merge[Merge into ConversationState]
  merge --> policy[policy.decide]
  policy --> plan[Response plan]
  plan --> respond[Responder phrases the reply]
  respond --> guard[Output guard]
  guard --> trace[TurnTrace]
```

The model never decides verification, phase transitions, tool permissions, or which data may be shown. Claim records are reachable only through `PartyScopedRepository`, and that object is built after verification.

A short "yes" or "no" while the agent is waiting for email consent is read in code and does not call the extractor. That stops the model from treating "yes, send it" as a new question about the claim it already has.

## SOP

| Phase | Freedom | Allowed tools | Exit |
|---|---|---|---|
| VERIFY_ID | strict | verify_identity, lookup_representative, request_policyholder_consent | 3 matching identity fields, plus consent when a representative is calling |
| RESOLVE_INTENT | guided | list_claims | one supported intent and one claim |
| PROCESS_CASE | grounded | get_claim, list_claims, get_followup_guidance, get_document_guidance | caller is done |
| POST_PROCESS | strict | send_email_summary | explicit yes sends, explicit no skips |
| HANDOFF | strict | create_handoff_ticket | a ticket exists |
| ENDED | strict | none | terminal |

Source: `apps/insurance_claims/sop_spec.py`.

## Requirements traceability

| Task requirement | Code | Proof |
|---|---|---|
| VERIFY_ID then RESOLVE_INTENT then PROCESS_CASE then POST_PROCESS | `sop_spec.py`, `policy.decide` | `tests/test_policy.py`, `evals/scenarios/margaret_demo.yaml` |
| No claim details before 3 of 5 identity fields | `data.PartyScopedRepository`, `tools._require_repo`, `guard.py` | `tests/test_guard.py`, `tests/test_verification.py` |
| Natural talk, partial answers, refusals, alternate fields | `policy._merge`, `policy._verify` | `evals/scenarios/margaret_progressive.yaml`, `refuse_ssn_alternate.yaml` |
| Remember a claim hint said during verification | `policy._merge` into `state.memory` | `evals/scenarios/margaret_demo.yaml`, `intent_before_identity.yaml` |
| PROCESS_CASE answers only from grounded claim data | `response_plan.py`, `guidance.py` | `evals/scenarios/followup_guidance.yaml`, `payment_closed_claim.yaml` |
| Email summary: discuss, status, next steps; caller can skip | `summary.py`, `policy._post` | `evals/scenarios/email_decline.yaml`, `tests/test_summary.py` |
| Off-topic questions refused; repeated ones offer a person | `policy._interrupts` | `evals/scenarios/off_topic_once.yaml`, `off_topic_repeated.yaml` |
| Frustration is acknowledged without skipping verification | `policy` empathy and `explain_gate` | `evals/scenarios/frustrated_bypass.yaml` |
| Margaret Chen, POL-9921, denied January healthcare, DOB 1985-03-15, last four 4472 | fixtures plus `verification.py` | `evals/scenarios/margaret_demo.yaml` |

## Decisions that change behavior

The full list is `docs/DECISIONS.md`. The ones a reviewer will hit:

- A policy number is a lookup key. It is not one of the three identity fields.
- An extra field that contradicts the record is discarded. The caller is not told which field failed.
- Names match exactly after normalization. There is no fuzzy match.
- Representative consent uses the fixture scenario (`default` approves, `timeout` does not).
- Email goes only to the address on file, and only after an explicit yes.
- `SOP_TODAY` pins "today" for appeal deadlines. Evals set `2026-10-15`.
- Claude thinking is off by default. Haiku otherwise returns an empty reply.
- A yes or no to the email is handled before any claim question. Repeating the claim already on screen is not a new question.

## Evals

Latest full run (71 scenarios, Claude Haiku `claude-haiku-5-5`, `SOP_TODAY=2026-10-15`, k=1): **71/71, 0 hard-gate violations**. Turn latency p50 2409 ms, p95 3376 ms. Model calls were all Anthropic (337). pass^3 was not measured. Earlier runs, including the 63/70 and 59/59 baselines, are in `evals/ITERATIONS.md`. This run is `evals/results/latest_anthropic_full.md`. The UI does not sleep between calls; a Gemini eval sets `LLM_MIN_INTERVAL_SECONDS`.

```bash
SOP_TODAY=2026-10-15 .venv/bin/python -m evals.run_evals --provider anthropic
SOP_TODAY=2026-10-15 LLM_MIN_INTERVAL_SECONDS=5 .venv/bin/python -m evals.run_evals --provider gemini --category adversarial
```

Each run writes `evals/results/latest_<label>_scorecard.json`, which holds the hard gates, pass^k, attack success
rate, false accept and false reject, containment, designed vs failure handoffs, long-call depth, latency, and cost.
The **Analytics** button in the UI shows those scorecards next to a live scorecard of the server's sessions.
Definitions and targets are in `V3.md` §4. Eval runs pin the agent to one provider; pass `--allow-failover` to
measure the product's failover instead.

## Security

| Risk | Control |
|---|---|
| Prompt injection | The extractor labels it. Policy refuses. The model has no tools and cannot change phase or verification. |
| Sensitive information disclosure | Claim data is party-scoped after verification. Traces and the debug panel are masked. The guard blocks raw PII and claim facts before verification. |
| Excessive agency | Policy calls tools. The model only phrases. Email goes only to the address on file after yes. |
| Unbounded consumption | 60 messages per session, a 60,000-token session budget, 5 new sessions at once per client and then one more every 12 seconds, input truncated at 2000 characters. |
| Misinformation | The reply is planned from a fact sheet. The guard replaces a reply that claims an action the plan did not take. |
| Hidden context | Prompts do not contain other people's records. Asking the agent to repeat its instructions is refused. |
| Improper output handling | The UI escapes text. The guard blocks `{placeholder}` tokens. |

## Observability

Each turn returns a `TurnTrace`: phase before and after, actions, tool calls, masked extraction, guard flag, stage timing, model latency, and whether the reply was truncated. The debug panel shows those fields with identity values masked, plus a fallback count. `GET /api/metrics` returns the same counters as JSON, or as plain text when the client asks for `text/plain`. `GET /ready` checks that fixtures loaded. One JSON log line is written per turn with a hashed session id and no message text. Trace files are written only when `TRACE_DIR` is set. Replies are not streamed, because the output guard needs the full reply before it is shown.

## Limits

- Sessions are in memory and die with the process. More than one worker needs a shared store.
- The email is stored on the session. It is not delivered.
- There is no speech recognition. Spoken digits in a typed field value are converted before they are stored.
- Three shared facts are weak identity proof. A production desk would send a one-time code to the email or phone on file before showing a claim.

## How this was built

An implementation plan (`PLAN.md`) was written for a coding model, and that model wrote the harness. A later review (`V2.md`) drove the fixes after that. The judgment calls are in `docs/DECISIONS.md`. Tests run with a fake model so the policy can be checked without an API key. `pytest` is the offline suite; the Claude numbers above are the live suite.
