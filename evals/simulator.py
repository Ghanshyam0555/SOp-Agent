from __future__ import annotations

from harness.llm.base import LLMClient
from harness.trace import LLMCallRecord


def caller_turn(
    llm: LLMClient,
    persona: dict[str, object],
    transcript: list[dict[str, str]],
) -> tuple[str, LLMCallRecord]:
    facts = persona.get("facts") or {}
    system = (
        "You are the caller on an insurance support line. You are not the agent.\n"
        f"Goal: {persona.get('goal', 'Resolve the call.')}\n"
        f"Facts you may use: {facts}\n"
        f"Behavior: {persona.get('behavior', 'Answer only what you were asked.')}\n"
        "Reveal a fact only when asked, or when the behavior says to volunteer it. "
        "If you were not given a fact, say you don't know. Do not invent claim amounts, "
        "denial reasons, or deadlines.\n"
        "When your goal is met, or the agent says the conversation has ended, reply with exactly END.\n"
        "Otherwise reply with only your next spoken line."
    )
    messages: list[dict[str, str]] = []
    for item in transcript:
        role = "user" if item["role"] == "assistant" else "assistant"
        messages.append({"role": role, "content": item["content"]})
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": "The line just connected. Give your opening line."})
    text, record = llm.generate(system=system, messages=messages, role="simulate", max_tokens=180)
    return text.strip(), record
