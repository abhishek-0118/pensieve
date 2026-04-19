"""Ranking and fusion logic for multi-signal code search."""

from __future__ import annotations

import fnmatch

from ..policy import RetrievalPolicy
from ..store.models import ChunkSearchResult


def reciprocal_rank_fusion(
    ranked_lists: list[list[ChunkSearchResult]],
    k: int = 60,
) -> list[ChunkSearchResult]:
    """Fuse multiple ranked lists using RRF.
    Score for doc d = sum(1 / (k + rank_i(d))) across all lists.
    """
    scores: dict[int, float] = {}
    best_result: dict[int, ChunkSearchResult] = {}

    for ranked_list in ranked_lists:
        for rank, result in enumerate(ranked_list):
            chunk_id = result.chunk.id
            if chunk_id is None:
                continue
            rrf_score = 1.0 / (k + rank + 1)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + rrf_score
            if chunk_id not in best_result or result.score > best_result[chunk_id].score:
                best_result[chunk_id] = result

    fused: list[ChunkSearchResult] = []
    for chunk_id, rrf_score in sorted(scores.items(), key=lambda x: x[1], reverse=True):
        r = best_result[chunk_id]
        fused.append(ChunkSearchResult(
            chunk=r.chunk, file_path=r.file_path,
            workspace=r.workspace, score=rrf_score,
            match_source=r.match_source, is_new=r.is_new))
    return fused


def apply_path_penalties(
    results: list[ChunkSearchResult],
    policy: RetrievalPolicy,
) -> list[ChunkSearchResult]:
    """Down-rank chunks whose paths match penalty globs."""
    if not policy.path_penalty_globs:
        return results
    mult = policy.path_penalty_multiplier
    out: list[ChunkSearchResult] = []
    for r in results:
        penalized = r
        for pattern in policy.path_penalty_globs:
            if fnmatch.fnmatch(r.file_path, pattern) or fnmatch.fnmatch(
                r.file_path.replace("\\", "/"), pattern
            ):
                penalized = ChunkSearchResult(
                    chunk=r.chunk,
                    file_path=r.file_path,
                    workspace=r.workspace,
                    score=r.score * mult,
                    match_source=r.match_source,
                    is_new=r.is_new,
                )
                break
        out.append(penalized)
    out.sort(key=lambda x: x.score, reverse=True)
    return out


def pack_within_budget(
    results: list[ChunkSearchResult],
    max_tokens: int,
) -> list[ChunkSearchResult]:
    """Greedily pack ranked results within a token budget."""
    packed: list[ChunkSearchResult] = []
    remaining = max_tokens
    for r in results:
        cost = r.chunk.token_count
        if cost <= remaining:
            packed.append(r)
            remaining -= cost
        if remaining <= 0:
            break
    return packed
