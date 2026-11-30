"""Failed verification attempts, keyed by a hash of the matched party's id.

The raw caller input is not stored. In-memory is enough for this demo; a production
deployment would use a shared store with the same window.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

_WINDOW = timedelta(hours=24)
_LIMIT = 5
_failures: dict[str, list[datetime]] = {}


class AttemptLedger:
    @staticmethod
    def reset() -> None:
        _failures.clear()

    @staticmethod
    def record(party_id: str, now: datetime | None = None) -> None:
        moment = now or datetime.now(timezone.utc)
        key = _key(party_id)
        recent = _recent(key, moment)
        recent.append(moment)
        _failures[key] = recent

    @staticmethod
    def blocked(party_id: str, now: datetime | None = None) -> bool:
        moment = now or datetime.now(timezone.utc)
        key = _key(party_id)
        recent = _recent(key, moment)
        _failures[key] = recent
        return len(recent) >= _LIMIT


def _key(party_id: str) -> str:
    return hashlib.sha256(party_id.encode()).hexdigest()


def _recent(key: str, moment: datetime) -> list[datetime]:
    return [stamp for stamp in _failures.get(key, []) if moment - stamp < _WINDOW]
