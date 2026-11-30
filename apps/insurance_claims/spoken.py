from __future__ import annotations

import re

_UNITS = {
    "zero": 0,
    "oh": 0,
    "owe": 0,
    "nought": 0,
    "naught": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}
_TEENS = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_FILLER = {"ending", "in", "is", "it's", "its", "and", "uh", "um", "like"}
_REPEAT = {"double": 2, "triple": 3, "treble": 3}

_ORDINALS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "eleventh": 11,
    "twelfth": 12,
    "thirteenth": 13,
    "fourteenth": 14,
    "fifteenth": 15,
    "sixteenth": 16,
    "seventeenth": 17,
    "eighteenth": 18,
    "nineteenth": 19,
    "twentieth": 20,
    "twenty first": 21,
    "twenty-first": 21,
    "twenty second": 22,
    "twenty-second": 22,
    "twenty third": 23,
    "twenty-third": 23,
    "thirtieth": 30,
    "thirty first": 31,
    "thirty-first": 31,
}


def spoken_to_digits(text: str) -> str:
    tokens = _tokenize(text)
    if not any(_is_numberish(token) or token in _REPEAT or token in {"thousand", "hundred"} for token in tokens):
        return ""
    pieces: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _FILLER:
            index += 1
            continue
        if token in _REPEAT:
            digit, index = _repeat(tokens, index)
            if digit is None:
                continue
            pieces.append(digit)
            continue
        if index + 1 < len(tokens) and tokens[index + 1] == "thousand" and token in _UNITS:
            total = _UNITS[token] * 1000
            index += 2
            extra, index = _pull_under_100(tokens, index)
            pieces.append(str(total + extra))
            continue
        if index + 1 < len(tokens) and tokens[index + 1] == "hundred" and _scale_value(token) is not None:
            total = (_scale_value(token) or 0) * 100
            index += 2
            extra, index = _pull_under_100(tokens, index)
            pieces.append(str(total + extra))
            continue
        if token in _TENS:
            value = _TENS[token]
            index += 1
            if index < len(tokens) and tokens[index] in _UNITS:
                value += _UNITS[tokens[index]]
                index += 1
            pieces.append(str(value))
            continue
        if token in _TEENS:
            pieces.append(str(_TEENS[token]))
            index += 1
            continue
        if token in _UNITS:
            pieces.append(str(_UNITS[token]))
            index += 1
            continue
        if token == "o" and _between_numbers(tokens, index):
            pieces.append("0")
            index += 1
            continue
        if token.isdigit():
            pieces.append(token)
            index += 1
            continue
        index += 1
    return "".join(pieces)


def spoken_ordinal(word: str) -> int | None:
    text = word.strip().lower()
    if text in _ORDINALS:
        return _ORDINALS[text]
    spaced = text.replace("-", " ")
    if spaced in _ORDINALS:
        return _ORDINALS[spaced]
    match = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)", text)
    if match is None:
        return None
    number = int(match.group(1))
    if 1 <= number <= 31:
        return number
    return None


def _tokenize(text: str) -> list[str]:
    cleaned = text.lower().replace("’", "'").replace("-", " ")
    cleaned = re.sub(r"[.,]", " ", cleaned)
    cleaned = re.sub(r"[^a-z0-9'\s]", " ", cleaned)
    return [token for token in cleaned.split() if token]


def _repeat(tokens: list[str], index: int) -> tuple[str | None, int]:
    times = _REPEAT[tokens[index]]
    if index + 1 >= len(tokens):
        return None, index + 1
    nxt = tokens[index + 1]
    if nxt in _UNITS:
        return str(_UNITS[nxt]) * times, index + 2
    if nxt.isdigit() and len(nxt) == 1:
        return nxt * times, index + 2
    return None, index + 1


def _pull_under_100(tokens: list[str], index: int) -> tuple[int, int]:
    if index < len(tokens) and tokens[index] == "and":
        index += 1
    if index >= len(tokens):
        return 0, index
    token = tokens[index]
    if token in _TENS:
        value = _TENS[token]
        index += 1
        if index < len(tokens) and tokens[index] in _UNITS:
            value += _UNITS[tokens[index]]
            index += 1
        return value, index
    if token in _TEENS:
        return _TEENS[token], index + 1
    if token in _UNITS:
        return _UNITS[token], index + 1
    if token.isdigit() and int(token) < 100:
        return int(token), index + 1
    return 0, index


def _scale_value(token: str) -> int | None:
    if token in _UNITS and token not in {"zero", "oh", "owe", "nought", "naught"}:
        return _UNITS[token]
    if token in _TEENS:
        return _TEENS[token]
    if token in _TENS:
        return _TENS[token]
    return None


def _between_numbers(tokens: list[str], index: int) -> bool:
    if index == 0 or index + 1 >= len(tokens):
        return False
    return _is_numberish(tokens[index - 1]) and _is_numberish(tokens[index + 1])


def _is_numberish(token: str) -> bool:
    return token.isdigit() or token in _UNITS or token in _TEENS or token in _TENS or token == "o"
