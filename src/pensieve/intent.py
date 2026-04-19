"""Heuristic query intent classification (zero API cost)."""

from __future__ import annotations

import re
from enum import Enum


class QueryIntent(str, Enum):
    LOCATE_SYMBOL = "LOCATE_SYMBOL"
    EXPLAIN_FLOW = "EXPLAIN_FLOW"
    EDIT_SCOPE = "EDIT_SCOPE"
    GENERAL_SEARCH = "GENERAL_SEARCH"


_LOCATE_PATTERNS = re.compile(
    r"\b(where\s+is|find\s+(definition|the)|definition\s+of|goto\s+|symbol\s+for)\b",
    re.I,
)
_FLOW_PATTERNS = re.compile(
    r"\b(why|how\s+does|call\s+chain|flow|trace|who\s+calls|dependency)\b",
    re.I,
)
_EDIT_PATTERNS = re.compile(
    r"\b(refactor|rename|move|extract|change\s+all|edit|modify|implement)\b",
    re.I,
)


def classify_intent(query: str) -> QueryIntent:
    q = query.strip()
    if not q:
        return QueryIntent.GENERAL_SEARCH
    if _LOCATE_PATTERNS.search(q):
        return QueryIntent.LOCATE_SYMBOL
    if _EDIT_PATTERNS.search(q):
        return QueryIntent.EDIT_SCOPE
    if _FLOW_PATTERNS.search(q):
        return QueryIntent.EXPLAIN_FLOW
    # CamelCase or dotted identifier hint
    if re.search(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b", q):
        return QueryIntent.LOCATE_SYMBOL
    if re.search(r"\b[a-zA-Z_][\w]*\.[a-zA-Z_][\w]*\b", q):
        return QueryIntent.LOCATE_SYMBOL
    return QueryIntent.GENERAL_SEARCH


def intent_top_k(intent: QueryIntent, base_top_k: int) -> int:
    """Scale candidate pool by intent (narrow for symbol lookup, wider for flow)."""
    if intent is QueryIntent.LOCATE_SYMBOL:
        return max(8, base_top_k // 2)
    if intent is QueryIntent.EXPLAIN_FLOW:
        return base_top_k + 10
    if intent is QueryIntent.EDIT_SCOPE:
        return base_top_k + 5
    return base_top_k
