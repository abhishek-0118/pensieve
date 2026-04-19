"""Local-only retrieval metrics (debugging and cost proof)."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

logger = logging.getLogger("pensieve.retrieval")


def log_retrieval_event(
    *,
    query_len: int,
    intent: str | None,
    chunk_count: int,
    token_estimate: int,
    workspace: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Structured log line for retrieval (local only; no network)."""
    payload: dict[str, Any] = {
        "ts": time.time(),
        "query_len": query_len,
        "intent": intent,
        "chunk_count": chunk_count,
        "token_estimate": token_estimate,
        "workspace": workspace,
    }
    if extra:
        payload["extra"] = extra
    logger.info("retrieval_metrics %s", json.dumps(payload, default=str))
