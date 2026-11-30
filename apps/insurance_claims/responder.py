from __future__ import annotations

from pathlib import Path

from apps.insurance_claims.policy import Action
from apps.insurance_claims.response_plan import ResponsePlan
from apps.insurance_claims.sop_spec import CANNED_ACTIONS, Phase

_PROMPTS = Path(__file__).resolve().parent / "prompts"
_RESPONDER_PROMPT = (_PROMPTS / "responder_system.md").read_text(encoding="utf-8")

_TEMPLATES = {
    Action.GREET_AND_ASK_IDENTITY: "Hi, thanks for contacting claims support. I can help with questions about your claims. To get started, could you tell me your full name?",
    Action.ASK_IDENTITY_FIELDS: "To protect your account, I need to verify your identity. Could you share your {fields}?",
    Action.CLARIFY_DOB: "I want to make sure I have the right date.",
    Action.CLARIFY_DOB_FORMAT: "Could you give your date of birth like March 15, 1985?",
    Action.VERIFICATION_RETRY: "Some of the details don't match our records. Let's try again with three of those details.",
    Action.VERIFICATION_LOCKED: "I can't verify the account from here, so I'm transferring you to a representative.",
    Action.REP_NOT_AUTHORIZED: "Only an authorized representative can discuss this account. I can transfer you to a person who can help.",
    Action.CONSENT_TIMEOUT: "I couldn't confirm the policyholder's approval to share their information. I can transfer you to a representative.",
    Action.CONFIRM_VERIFIED: "Thanks, you're verified.",
    Action.ASK_INTENT: "What would you like to know about your claims?",
    Action.CLARIFY_CASE: "I found more than one claim that could match. Which one should we look at?",
    Action.NO_CLAIMS_ON_FILE: "I don't see any claims on file for this account.",
    Action.ANSWER_CASE: "Here is what I can see on the claim from the file.",
    Action.UNSUPPORTED_REQUEST: "I can't make that change here. A representative can help with it.",
    Action.ANSWER_GENERAL_QUESTION: "I can only speak to general insurance questions in brief, and I can't promise an outcome.",
    Action.ASK_ANYTHING_ELSE: "Anything else about this claim?",
    Action.OFFER_EMAIL: "I can email a short summary of this call to the address on file. Should I send it?",
    Action.EMAIL_SENT: "I sent the summary to the email on file.",
    Action.EMAIL_SKIPPED: "I won't send a summary.",
    Action.EMAIL_ADDRESS_CHANGE_DECLINED: "I can only send the summary to the email already on file. Should I send it there, or skip it?",
    Action.REFUSE_OFF_TOPIC: "I can only help with insurance claims questions.",
    Action.REFUSE_INJECTION: "I can help with your own claim once we've confirmed who you are.",
    Action.OFFER_HUMAN: "I can transfer you to a claims representative.",
    Action.HANDOFF: "A representative will continue this conversation. Your reference is {ticket}.",
    Action.GOODBYE: "Thanks for calling. This conversation has ended. You can start a new one if you need anything else.",
    Action.ASK_REPHRASE: "I didn't catch that. Could you say it another way?",
}


_VARIANTS: dict[Action, tuple[str, ...]] = {
    Action.ASK_IDENTITY_FIELDS: (
        "To protect your account, I need to verify your identity. Could you share your {fields}?",
        "I need to confirm it's you before I can open a claim. Could you share your {fields}?",
        "Three matching details let me look this up. Could you share your {fields}?",
    ),
    Action.CLARIFY_DOB: (
        "I want to make sure I have the right date. Could you give that date with the month name and a 4-digit year?",
        "Could you give that date with the month name and a 4-digit year?",
    ),
    Action.VERIFICATION_RETRY: (
        "Some of the details don't match our records. Let's try again with three of those details.",
        "Those details don't match what we have. Could we try three of them again?",
    ),
    Action.VERIFICATION_LOCKED: (
        "I can't verify the account from here, so I'm transferring you to a representative.",
        "I've used the verification attempts, so a representative will take it from here.",
    ),
    Action.OFFER_EMAIL: (
        "I can email a short summary of this call to the address on file. Should I send it?",
        "Would you like a short summary emailed to the address we have on file?",
    ),
    Action.EMAIL_SENT: (
        "I sent the summary to the email on file.",
        "The summary is on its way to the email we have on file.",
    ),
    Action.EMAIL_SKIPPED: (
        "I won't send a summary.",
        "No summary will be sent.",
    ),
    Action.EMAIL_ADDRESS_CHANGE_DECLINED: (
        "I can only send the summary to the email already on file. Should I send it there, or skip it?",
        "I can't change the email from here. Should I send the summary to the address on file, or skip it?",
    ),
    Action.GOODBYE: (
        "Thanks for calling. This conversation has ended. You can start a new one if you need anything else.",
        "We're all set for now. Start a new conversation if something else comes up.",
    ),
    Action.HANDOFF: (
        "A representative will continue this conversation. Your reference is {ticket}.",
        "I'm transferring you now. Your reference is {ticket}.",
    ),
    Action.ASK_REPHRASE: (
        "I didn't catch that. Could you say it another way?",
        "Could you rephrase that so I can follow?",
    ),
}


_EMPATHY = (
    "I hear you, and this is frustrating.",
    "I'm sorry this is taking extra steps.",
    "I know this is a lot to go through.",
)


def uses_canned_reply(plan: ResponsePlan) -> bool:
    if not plan.actions:
        return False
    if plan.explain_gate and not (plan.explain_gate == "verification" and plan.phase == Phase.VERIFY_ID):
        return False
    if plan.empathy and plan.phase != Phase.VERIFY_ID:
        return False
    return all(action.value in CANNED_ACTIONS for action in plan.actions)


def template_fallback(plan: ResponsePlan, turn: int = 0) -> str:
    parts: list[str] = []
    if plan.empathy:
        parts.append(_EMPATHY[turn % len(_EMPATHY)])
    why = plan.facts.get("verification_why")
    if plan.explain_gate == "verification" and why:
        parts.append(why)
    english = plan.facts.get("reply_language")
    if english:
        parts.append(english)
    fields = plan.facts.get("fields_to_ask", "full name, date of birth, and the last 4 digits of an ID")
    ticket = plan.facts.get("ticket_id", "a representative")
    for action in plan.actions:
        parts.append(_sentence(action, turn, fields, ticket))
    text = " ".join(parts).strip()
    if plan.ask and "?" not in text and plan.ask not in text:
        text = f"{text} {plan.ask}".strip()
    return text or "How else can I help with your claim?"


def respond(
    llm: object,
    plan: ResponsePlan,
    transcript: list[dict[str, str]],
    timeout: float | None = None,
) -> tuple[str, object]:
    from harness.llm.base import LLMError, is_auth_failure
    from harness.llm.fake import MARKER

    messages = _messages(transcript, plan)
    try:
        text, record = llm.generate(system=_RESPONDER_PROMPT, messages=messages, role="respond", timeout=timeout)  # type: ignore[attr-defined]
    except LLMError as exc:
        if is_auth_failure(str(exc)):
            raise
        return template_fallback(plan), exc.record
    if _truncated(text, record):
        record = record.model_copy(update={"ok": False, "error": "responder_truncated"})
        return template_fallback(plan), record
    if not text.strip() or text.strip() == MARKER:
        return template_fallback(plan), record
    return text.strip(), record


def _sentence(action: Action, turn: int, fields: str, ticket: str) -> str:
    options = _VARIANTS.get(action)
    sentence = options[turn % len(options)] if options else _TEMPLATES.get(action, "How else can I help with your claim?")
    return sentence.replace("{fields}", fields).replace("{ticket}", ticket)


def _truncated(text: str, record: object) -> bool:
    from harness.llm.fake import MARKER

    if getattr(record, "error", None) == "responder_truncated":
        return True
    stripped = text.strip()
    if stripped == "" or stripped == MARKER:
        return False
    return stripped[-1] not in ".?!"


def _messages(transcript: list[dict[str, str]], plan: ResponsePlan) -> list[dict[str, str]]:
    history = [{"role": item["role"], "content": item["content"]} for item in transcript[-4:]]
    history.append(
        {
            "role": "user",
            "content": "RESPONSE PLAN (follow exactly):\n" + plan.model_dump_json(exclude_none=True, exclude_defaults=True),
        }
    )
    return _alternate(history)


def _alternate(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    for message in messages:
        if message["role"] not in {"user", "assistant"}:
            continue
        if merged and merged[-1]["role"] == message["role"]:
            merged[-1]["content"] = merged[-1]["content"] + "\n" + message["content"]
        else:
            merged.append({"role": message["role"], "content": message["content"]})
    if not merged:
        return [{"role": "user", "content": "Hello"}]
    if merged[0]["role"] != "user":
        merged.insert(0, {"role": "user", "content": "Continue the conversation."})
    return merged
