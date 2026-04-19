"""Retrieval planner: heuristic by default; optional OpenAI when configured."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from .intent import QueryIntent, classify_intent

logger = logging.getLogger("pensieve.planner")


def heuristic_plan(goal: str, max_tokens_ceiling: int) -> dict[str, Any]:
    """Zero-API-cost structured plan from keywords and intent."""
    intent = classify_intent(goal)
    words = [w for w in re.split(r"\W+", goal) if len(w) > 2][:12]
    sub_queries = list(dict.fromkeys(words[:5]))
    if intent is QueryIntent.LOCATE_SYMBOL and words:
        sub_queries.insert(0, words[0])
    plan: dict[str, Any] = {
        "intent": intent.value,
        "sub_queries": sub_queries or [goal[:80]],
        "prioritize_paths": [],
        "symbols_to_trace": [],
        "max_tokens": min(max_tokens_ceiling, 4000),
        "notes": "heuristic_plan",
    }
    return plan


def plan_retrieval(
    goal: str,
    *,
    max_tokens_ceiling: int = 4000,
    session_summary: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Return a JSON-serializable plan. Uses OpenAI only if PENSIEVE_PLANNER_OPENAI_API_KEY is set."""
    api_key = os.environ.get("PENSIEVE_PLANNER_OPENAI_API_KEY", "")
    use_model = model or os.environ.get("PENSIEVE_PLANNER_MODEL", "gpt-4o-mini")
    if api_key:
        try:
            return _openai_plan(goal, session_summary, max_tokens_ceiling, api_key, use_model)
        except Exception:
            logger.exception("OpenAI planner failed; falling back to heuristic")
    return heuristic_plan(goal, max_tokens_ceiling)


def _openai_plan(
    goal: str,
    session_summary: str,
    max_tokens_ceiling: int,
    api_key: str,
    model: str,
) -> dict[str, Any]:
    from urllib.request import Request, urlopen

    system = (
        "You output only compact JSON with keys: intent (string), sub_queries (string array), "
        "prioritize_paths (string array), symbols_to_trace (string array), max_tokens (int), notes (string). "
        "Keep sub_queries short; max_tokens must be <= the ceiling given."
    )
    user = json.dumps(
        {"goal": goal, "session_summary": session_summary, "ceiling": max_tokens_ceiling},
    )
    body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        },
    ).encode()
    req = Request(
        "https://api.openai.com/v1/chat/completions",
        data=body,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(req, timeout=60) as resp:
        raw = json.loads(resp.read().decode())
    text = raw["choices"][0]["message"]["content"]
    data = json.loads(text)
    if "max_tokens" in data:
        data["max_tokens"] = min(int(data["max_tokens"]), max_tokens_ceiling)
    data.setdefault("notes", "openai_plan")
    return data
