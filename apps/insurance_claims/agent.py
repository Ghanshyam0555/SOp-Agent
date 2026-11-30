from __future__ import annotations

import re
import time
from pathlib import Path

from pydantic import BaseModel

from apps.insurance_claims.consent import ConsentService
from apps.insurance_claims.data import FixtureData
from apps.insurance_claims.extraction import TurnExtraction, make_extraction, sanitize
from apps.insurance_claims.fast_extract import fast_short_reply, merge_structured
from apps.insurance_claims.guard import check as guard_check
from apps.insurance_claims.policy import Decision, decide
from apps.insurance_claims.responder import respond, template_fallback, uses_canned_reply
from apps.insurance_claims.response_plan import build_response_plan
from apps.insurance_claims.state import ConversationState
from apps.insurance_claims.tools import ToolContext
from harness.config import Settings
from harness.llm.base import LLMClient, LLMError, is_auth_failure
from harness.llm.factory import build_llm
from harness.logging import configure
from harness.session import SessionRecord, new_session_id
from harness.telemetry import METRICS, prompt_fingerprint, session_hash, tracer
from harness.trace import LLMCallRecord, TurnTrace, mask_dob, mask_email, mask_last4, mask_name, mask_phone

GREETING = (
    "Hi, thanks for contacting claims support. I can help with questions about your claims. "
    "To get started, could you tell me your full name?"
)
_PROMPTS = Path(__file__).resolve().parent / "prompts"
_EXTRACTOR_PROMPT = (_PROMPTS / "extractor_system.md").read_text(encoding="utf-8")
_MAX_CHARS = 2000


class ModelAuthError(Exception):
    """The provider rejected the API key. The turn is not applied."""


class TurnResult(BaseModel):
    reply: str
    debug: dict[str, object]
    trace: TurnTrace


class InsuranceAgent:
    def __init__(self, data: FixtureData, settings: Settings) -> None:
        self.data = data
        self.settings = settings
        self._topics = {topic.topic for topic in data.guidelines.claim_followup_guidance}
        self._prompt_sha = prompt_fingerprint(_EXTRACTOR_PROMPT)
        self._logger = configure()

    def new_session(self, llm: LLMClient, consent_scenario: str) -> tuple[SessionRecord, str]:
        state = ConversationState(session_id=new_session_id())
        state.transcript.append({"role": "assistant", "content": GREETING})
        consent = ConsentService(
            self.data.consent,
            consent_scenario,
            self.settings.consent_poll_interval_seconds,
        )
        tools = ToolContext(state=state, data=self.data, consent=consent)
        record = SessionRecord(state=state, traces=[], llm=llm, consent_scenario=consent_scenario, tools=tools)
        return record, GREETING

    def handle_turn(self, session: SessionRecord, user_message: str) -> TurnResult:
        state = session.state
        started = time.perf_counter()
        phase_before = state.phase.value
        awaiting_before = state.awaiting
        text = user_message.strip()
        if text == "":
            reply = "Could you type your question?"
            return self._finish(session, reply, TurnExtraction.empty(), Decision(), True, started, phase_before, awaiting_before, False)
        if len(text) > _MAX_CHARS:
            text = text[:_MAX_CHARS]
        state.turn += 1
        state.transcript.append({"role": "user", "content": text})
        deadline_hit = False
        extract_started = time.perf_counter()
        try:
            over_budget = _tokens_used(session) >= self.settings.session_token_budget
            if over_budget and not _recent_progress(session):
                extraction, failed, llm_calls, extraction_path, deadline_hit = (
                    make_extraction(wants_human=True),
                    False,
                    [],
                    "budget",
                    False,
                )
            else:
                extraction, failed, llm_calls, extraction_path, deadline_hit = self._extract(
                    session,
                    state,
                    self._remaining(started),
                    degraded=over_budget,
                )
        except ModelAuthError:
            state.transcript.pop()
            state.turn -= 1
            raise
        extract_ms = _elapsed_ms(extract_started)
        policy_started = time.perf_counter()
        tools = session.tools
        if tools is None:
            raise RuntimeError("session has no tools")
        decision = decide(state, extraction, tools, self.settings, extraction_failed=failed)
        plan = build_response_plan(decision, state, self.settings.today, self.data)
        policy_ms = _elapsed_ms(policy_started)
        respond_started = time.perf_counter()
        canned = self.settings.canned_strict_replies and uses_canned_reply(plan)
        if failed or canned:
            reply, record = template_fallback(plan, state.turn), None
        elif self._remaining(started) <= 0:
            reply, record = template_fallback(plan, state.turn), None
            deadline_hit = True
        else:
            try:
                history = state.transcript[-2:] if over_budget else state.transcript
                reply, record = respond(session.llm, plan, history, timeout=self._remaining(started))
            except LLMError as exc:
                if is_auth_failure(str(exc)):
                    raise ModelAuthError(str(exc)) from exc
                if _is_deadline(exc):
                    reply, record = template_fallback(plan, state.turn), exc.record
                    deadline_hit = True
                else:
                    raise
            if record is not None:
                llm_calls.append(record)
        respond_ms = _elapsed_ms(respond_started)
        reply = _include_required_facts(reply, plan)
        truncated = bool(record is not None and getattr(record, "error", None) == "responder_truncated")
        guard_started = time.perf_counter()
        reply, triggered = guard_check(reply, plan, state, self.data)
        guard_ms = _elapsed_ms(guard_started)
        if state.identity.full_ssn_given and "last 4" not in reply.lower() and "last four" not in reply.lower():
            reply = f"{reply.rstrip()} Only the last 4 digits are needed."
        allowed = [value for value in plan.facts.values() if value] + [snippet.text for snippet in plan.snippets]
        return self._finish(
            session,
            reply,
            extraction,
            decision,
            failed,
            started,
            phase_before,
            awaiting_before,
            triggered,
            llm_calls,
            tools,
            allowed,
            extraction_path,
            truncated,
            deadline_hit,
            extract_ms,
            policy_ms,
            respond_ms,
            guard_ms,
        )

    def debug_view(self, session: SessionRecord, decision: Decision | None = None) -> dict[str, object]:
        state = session.state
        last = session.traces[-1] if session.traces else None
        return {
            "phase": state.phase.value,
            "awaiting": state.awaiting,
            "identity": _masked_identity(state),
            "verification": {
                "status": state.verification.status,
                "attempts": state.verification.failed_attempts,
                "consent_status": state.verification.consent_status,
            },
            "caller": {
                "role": state.caller.role,
                "rep_name": mask_name(state.caller.rep_name) if state.caller.rep_name else None,
                "consent_status": state.verification.consent_status,
            },
            "memory": {
                "intents": list(state.memory.intents),
                "case_hints": state.memory.case_hints.model_dump(),
                "notes": list(state.memory.notes),
                "hint_source_turn": state.memory.hint_source_turn,
            },
            "case": {
                "selected_case_id": state.case.selected_case_id,
                "candidates": list(state.case.candidate_case_ids),
                "active_intent": state.case.active_intent,
            },
            "guardrails": {
                "off_topic_count": state.scope.off_topic_count,
                "emotion": state.emotion.last,
                "intensity": state.emotion.intensity,
                "pushback_count": state.emotion.pushback_count,
                "guard_triggered": last.guard_triggered if last else False,
            },
            "email": {
                "decision": state.post.decision,
                "sent": state.post.sent,
            },
            "outbox": [
                {"to": mask_email(item.to), "subject": item.subject, "body_text": item.body_text}
                for item in state.outbox
            ],
            "last_decision": {
                "actions": [action.value for action in decision.actions],
                "reasons": list(decision.reasons),
            }
            if decision is not None
            else None,
            "handoff_ticket_id": state.handoff_ticket_id,
            "last_turn": _last_turn(last),
        }

    def _remaining(self, started: float) -> float:
        return self.settings.turn_deadline_seconds - (time.perf_counter() - started)

    def _extract(
        self,
        session: SessionRecord,
        state: ConversationState,
        timeout: float,
        *,
        degraded: bool = False,
    ) -> tuple[TurnExtraction, bool, list, str, bool]:
        latest = ""
        for message in reversed(state.transcript):
            if message["role"] == "user":
                latest = message["content"]
                break
        fast = fast_short_reply(latest, state.awaiting)
        if fast is not None:
            return fast, False, [], "fast", False
        if timeout <= 0:
            return TurnExtraction.empty(), True, [], "deadline", True
        messages = _extractor_messages(state, self.settings.today.isoformat(), degraded=degraded)
        try:
            parsed, record = session.llm.extract(
                system=_EXTRACTOR_PROMPT,
                messages=messages,
                schema=TurnExtraction,
                role="extract",
                timeout=timeout,
            )
            cleaned = sanitize(parsed, self._topics)
            merged, structured = merge_structured(latest, cleaned, state.awaiting)
            if degraded:
                path = "degraded"
            else:
                path = "fast+llm" if structured else "llm"
            return merged, False, [record], path, False
        except LLMError as exc:
            if is_auth_failure(str(exc)):
                raise ModelAuthError(str(exc)) from exc
            if _is_deadline(exc):
                return TurnExtraction.empty(), True, [exc.record], "deadline", True
            backup = self._backup_client(session.llm)
            if backup is not None:
                self._logger.info("provider_failover", extra={"session_id": session_hash(state.session_id), "path": "extract"})
                try:
                    parsed, record = backup.extract(
                        system=_EXTRACTOR_PROMPT,
                        messages=messages,
                        schema=TurnExtraction,
                        role="extract",
                        timeout=timeout,
                    )
                    cleaned = sanitize(parsed, self._topics)
                    merged, structured = merge_structured(latest, cleaned, state.awaiting)
                    return merged, False, [exc.record, record], "fast+llm" if structured else "llm", False
                except LLMError:
                    return TurnExtraction.empty(), True, [exc.record], "llm", False
            return TurnExtraction.empty(), True, [exc.record], "llm", False

    def _finish(
        self,
        session: SessionRecord,
        reply: str,
        extraction: TurnExtraction,
        decision: Decision,
        failed: bool,
        started: float,
        phase_before: str,
        awaiting_before: str,
        triggered: bool,
        llm_calls: list | None = None,
        tools: ToolContext | None = None,
        allowed_facts: list[str] | None = None,
        extraction_path: str = "llm",
        responder_truncated: bool = False,
        deadline_hit: bool = False,
        extract_ms: int = 0,
        policy_ms: int = 0,
        respond_ms: int = 0,
        guard_ms: int = 0,
    ) -> TurnResult:
        state = session.state
        state.transcript.append({"role": "assistant", "content": reply})
        trace = TurnTrace(
            turn=state.turn,
            phase_before=phase_before,
            phase_after=state.phase.value,
            awaiting_before=awaiting_before,
            extraction=_masked_extraction(extraction),
            extraction_failed=failed,
            decision={"actions": [action.value for action in decision.actions], "reasons": list(decision.reasons)},
            tool_calls=list(tools.tool_calls) if tools is not None else [],
            response_action=decision.actions[-1].value if decision.actions else "",
            guard_triggered=triggered,
            llm_calls=llm_calls or [],
            allowed_facts=allowed_facts or [],
            latency_ms=int((time.perf_counter() - started) * 1000),
            extract_ms=extract_ms,
            policy_ms=policy_ms,
            respond_ms=respond_ms,
            guard_ms=guard_ms,
            total_ms=int((time.perf_counter() - started) * 1000),
            extraction_path=extraction_path,
            responder_truncated=responder_truncated,
            deadline_hit=deadline_hit,
            policy_number_unparsed=state.identity.policy_number_unparsed,
            prompt_sha=self._prompt_sha,
        )
        METRICS.record_turn(trace)
        self._log_turn(state.session_id, trace)
        self._write_trace(state.session_id, trace)
        with tracer().start_as_current_span("invoke_agent"):
            pass
        if tools is not None:
            tools.tool_calls.clear()
        session.traces.append(trace)
        session.message_count += 1
        return TurnResult(reply=reply, debug=self.debug_view(session, decision), trace=trace)

    def _log_turn(self, session_id: str, trace: TurnTrace) -> None:
        self._logger.info(
            "turn_completed",
            extra={
                "session_id": session_hash(session_id),
                "turn": trace.turn,
                "phase_before": trace.phase_before,
                "phase_after": trace.phase_after,
                "actions": ",".join(str(action) for action in trace.decision.get("actions", [])),
                "tools": ",".join(call.name for call in trace.tool_calls),
                "guard_triggered": trace.guard_triggered,
                "extraction_path": trace.extraction_path,
                "latency_ms": trace.latency_ms,
                "llm": ",".join(f"{call.role}:{call.latency_ms}" for call in trace.llm_calls),
            },
        )

    def _write_trace(self, session_id: str, trace: TurnTrace) -> None:
        if not self.settings.trace_dir:
            return
        directory = Path(self.settings.trace_dir)
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / f"{session_id}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(trace.model_dump_json() + "\n")


    def _backup_client(self, primary: LLMClient) -> LLMClient | None:
        for name in ("anthropic", "openai", "gemini"):
            if name == primary.provider:
                continue
            try:
                return build_llm(self.settings, provider_override=name)
            except ValueError:
                continue
        return None


def _include_required_facts(reply: str, plan: object) -> str:
    facts = getattr(plan, "facts", {})
    actions = getattr(plan, "actions", [])
    english = str(facts.get("reply_language", ""))
    if english and "english" not in reply.lower():
        reply = f"{reply.rstrip()} {english}"
    if not any(getattr(action, "value", "") == "ANSWER_CASE" for action in actions):
        return reply
    reason = str(facts.get("denial_reason", ""))
    distinctive = [word for word in re.findall(r"[A-Za-z]{6,}", reason) if word.lower() not in reply.lower()]
    if reason and distinctive:
        reply = f"{reply.rstrip()} {reason}"
    for snippet in getattr(plan, "snippets", []):
        if getattr(snippet, "source", "") == "receipt_confirmation" and "intake" not in reply.lower():
            reply = f"{reply.rstrip()} {snippet.text}"
    return reply


def _tokens_used(session: SessionRecord) -> int:
    total = 0
    for trace in session.traces:
        for call in trace.llm_calls:
            total += int(call.input_tokens or 0) + int(call.output_tokens or 0)
    return total


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _is_deadline(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    return "timeout" in name or "timed out" in text or "deadline" in text


def _extractor_messages(state: ConversationState, today: str, *, degraded: bool = False) -> list[dict[str, str]]:
    last_agent = ""
    for message in reversed(state.transcript[:-1]):
        if message["role"] == "assistant":
            last_agent = message["content"]
            break
    header = f"phase={state.phase.value} awaiting={state.awaiting} today={today}\nLast agent message: {last_agent}"
    if degraded:
        header += "\nEarlier: " + _history_summary(state)
    window = 2 if degraded else 6
    messages = [{"role": "user", "content": header}]
    for item in state.transcript[-window:]:
        messages.append({"role": item["role"], "content": item["content"]})
    return _alternate(messages)


def _history_summary(state: ConversationState) -> str:
    discussed = ", ".join(state.case.claims_discussed) or "none"
    return (
        f"verified={state.verification.status} case={state.case.selected_case_id or 'none'} "
        f"discussed={discussed} intent={state.case.active_intent or 'none'}"
    )


def _recent_progress(session: SessionRecord, turns: int = 4) -> bool:
    progress = {"ANSWER_CASE", "CONFIRM_VERIFIED", "OFFER_EMAIL", "EMAIL_SENT"}
    for trace in session.traces[-turns:]:
        actions = trace.decision.get("actions") or []
        if isinstance(actions, list) and any(action in progress for action in actions):
            return True
    return False


def _alternate(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    for message in messages:
        if merged and merged[-1]["role"] == message["role"]:
            merged[-1]["content"] += "\n" + message["content"]
            continue
        merged.append({"role": message["role"], "content": message["content"]})
    if merged and merged[0]["role"] != "user":
        merged.insert(0, {"role": "user", "content": "Continue."})
    return merged


def _last_turn(trace: TurnTrace | None) -> dict[str, object] | None:
    if trace is None:
        return None
    return {
        "actions": trace.decision.get("actions", []),
        "reasons": trace.decision.get("reasons", []),
        "tools": [call.model_dump() for call in trace.tool_calls],
        "guard_triggered": trace.guard_triggered,
        "latency_ms": trace.latency_ms,
        "llm_calls": [call.model_dump() for call in trace.llm_calls],
        "failover": _failover_label(trace.llm_calls),
    }


def _failover_label(calls: list[LLMCallRecord]) -> str | None:
    hops = [
        f"{earlier.provider} → {later.provider}"
        for earlier, later in zip(calls, calls[1:], strict=False)
        if not earlier.ok and later.ok and earlier.provider != later.provider
    ]
    return ", ".join(hops) or None


def _masked_identity(state: ConversationState) -> dict[str, object]:
    slots = state.identity
    fields: dict[str, object] = {}
    values = {
        "full_name": mask_name(slots.full_name) if slots.full_name else None,
        "dob": mask_dob(slots.dob) if slots.dob else None,
        "phone": mask_phone(slots.phone) if slots.phone else None,
        "email": mask_email(slots.email) if slots.email else None,
        "id_last4": mask_last4(slots.id_last4) if slots.id_last4 else None,
    }
    for name, masked in values.items():
        if name in slots.refused:
            status = "refused"
        elif masked:
            status = "collected"
        else:
            status = "missing"
        fields[name] = {"status": status, "masked": masked if status == "collected" else None}
    fields["provided_count"] = len(slots.provided_fields())
    fields["required"] = 3
    return fields


def _masked_extraction(extraction: TurnExtraction) -> dict[str, object]:
    identity = extraction.identity
    present = [
        name
        for name, value in {
            "full_name": identity.full_name,
            "dob": identity.dob_raw,
            "phone": identity.phone_raw,
            "email": identity.email_raw,
            "id_last4": identity.id_last4_raw,
            "policy_number": identity.policy_number,
        }.items()
        if value
    ]
    return {
        "fields_present": present,
        "refused_fields": list(extraction.refused_fields),
        "caller_role": extraction.caller_role,
        "intents": list(extraction.intents),
        "case_type": extraction.case_type,
        "case_status": extraction.case_status,
        "case_month": extraction.case_month,
        "case_year": extraction.case_year,
        "case_id": extraction.case_id,
        "followup_topic": extraction.followup_topic,
        "scope": extraction.scope,
        "emotion": extraction.emotion,
        "emotion_intensity": extraction.emotion_intensity,
        "yes_no": extraction.yes_no,
        "wants_human": extraction.wants_human,
        "wants_to_end": extraction.wants_to_end,
        "pushback": extraction.pushback_on_required_step,
    }
