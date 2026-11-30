from __future__ import annotations

import re
import time
from collections.abc import Callable


def call_with_retries(
    fn: Callable[[], object],
    *,
    min_interval: float,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    deadline: float | None = None,
) -> object:
    attempts = 6 if min_interval > 0 else 2
    cap = None if min_interval > 0 else 2.0
    next_at = 0.0
    spent = 0.0
    last_error: Exception | None = None

    def pause(seconds: float) -> bool:
        nonlocal spent
        if deadline is not None:
            seconds = min(seconds, deadline - spent)
        if seconds <= 0:
            return False
        sleep(seconds)
        spent += seconds
        return True

    for attempt in range(attempts):
        if min_interval > 0:
            wait = next_at - now()
            if wait > 0 and not pause(wait):
                break
            next_at = now() + min_interval
        try:
            return fn()
        except Exception as exc:
            if not _retryable(str(exc)) or attempt == attempts - 1:
                raise
            last_error = exc
            delay = _retry_delay(str(exc), attempt, cap)
            if deadline is not None and spent + delay > deadline:
                raise
            if not pause(delay):
                raise
    if last_error is None:
        raise RuntimeError("provider call failed")
    raise last_error


def _retryable(text: str) -> bool:
    lowered = text.lower()
    if "perday" in lowered:
        return False
    return "429" in text or "503" in text or "resource_exhausted" in lowered


def _retry_delay(text: str, attempt: int, cap: float | None) -> float:
    seconds = re.search(r"retry in ([0-9.]+)\s*s", text, re.IGNORECASE)
    millis = re.search(r"retry in ([0-9.]+)\s*ms", text, re.IGNORECASE)
    if seconds is not None:
        delay = float(seconds.group(1)) + 1
    elif millis is not None:
        delay = max(float(millis.group(1)) / 1000 + 0.5, 12)
    else:
        delay = min(30, 5 * (attempt + 1))
    if cap is None:
        return delay
    return min(delay, cap)
