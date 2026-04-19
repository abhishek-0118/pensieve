"""In-process session state for incremental context (MCP lifetime)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SessionState:
    seen_chunk_ids: set[int] = field(default_factory=set)
    pinned_paths: set[str] = field(default_factory=set)
    last_intent: str | None = None
    cumulative_tokens: int = 0


class SessionStore:
    """Maps session_id to working set (chunk ids already sent to the LLM)."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionState] = {}

    def get(self, session_id: str) -> SessionState:
        if session_id not in self._sessions:
            self._sessions[session_id] = SessionState()
        return self._sessions[session_id]

    def record_chunks(self, session_id: str, chunk_ids: list[int], token_total: int, intent: str | None) -> None:
        st = self.get(session_id)
        for cid in chunk_ids:
            if cid:
                st.seen_chunk_ids.add(cid)
        st.cumulative_tokens += token_total
        if intent:
            st.last_intent = intent

    def clear_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
