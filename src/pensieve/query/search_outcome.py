"""Structured search outcome for MCP and metrics."""

from __future__ import annotations

from dataclasses import dataclass

from ..store.models import ChunkSearchResult


@dataclass
class SearchOutcome:
    results: list[ChunkSearchResult]
    intent: str | None
    skipped_seen_count: int
    new_chunk_count: int
    repeated_in_index_count: int
    total_tokens: int
