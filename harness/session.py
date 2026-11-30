from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from apps.insurance_claims.state import ConversationState
from apps.insurance_claims.tools import ToolContext
from harness.llm.base import LLMClient
from harness.trace import TurnTrace


@dataclass
class SessionRecord:
    state: ConversationState
    traces: list[TurnTrace]
    llm: LLMClient
    consent_scenario: str
    tools: ToolContext | None = None
    created_at: float = field(default_factory=time.time)
    last_access: float = field(default_factory=time.time)
    message_count: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class SessionStore:
    def __init__(self, ttl_minutes: int) -> None:
        self._ttl_seconds = ttl_minutes * 60
        self._lock = threading.Lock()
        self._items: dict[str, SessionRecord] = {}

    def put(self, record: SessionRecord) -> None:
        with self._lock:
            self._evict()
            self._items[record.state.session_id] = record

    def get(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            self._evict()
            record = self._items.get(session_id)
            if record is None:
                return None
            record.last_access = time.time()
            return record

    def all(self) -> list[SessionRecord]:
        with self._lock:
            self._evict()
            return list(self._items.values())

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._items.pop(session_id, None)

    def _evict(self) -> None:
        cutoff = time.time() - self._ttl_seconds
        stale = [key for key, record in self._items.items() if record.last_access < cutoff]
        for key in stale:
            del self._items[key]


def new_session_id() -> str:
    return uuid.uuid4().hex
