from __future__ import annotations

from pathlib import Path

_PATH = Path(__file__).resolve().parent / "prompts" / "insurance_glossary.md"


def glossary_answer(text: str) -> str:
    lowered = text.lower()
    entries = []
    for line in _PATH.read_text(encoding="utf-8").splitlines():
        term, _, meaning = line.partition(":")
        if term and meaning:
            entries.append((term.strip(), meaning.strip()))
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    for term, meaning in entries:
        if term.lower() in lowered:
            return f"{term}: {meaning}"
    return "I can't advise on that from here. A claims representative can."
