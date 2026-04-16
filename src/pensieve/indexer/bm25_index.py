"""BM25 text index over code chunks for keyword retrieval."""

from __future__ import annotations

import re
from dataclasses import dataclass

from rank_bm25 import BM25Okapi


def tokenize(text: str) -> list[str]:
    """Split code into searchable tokens: identifiers, keywords, camelCase parts."""
    raw_tokens = re.findall(r"[a-zA-Z_]\w*", text)
    tokens: list[str] = []
    for t in raw_tokens:
        tokens.append(t.lower())
        parts = _split_camel(t)
        if len(parts) > 1:
            tokens.extend(p.lower() for p in parts)
    return tokens


def _split_camel(name: str) -> list[str]:
    parts = re.sub(r"([A-Z])", r" \1", name).split()
    result = []
    for p in parts:
        sub = p.split("_")
        result.extend(s for s in sub if s)
    return result


@dataclass
class BM25SearchResult:
    chunk_id: int
    score: float


class BM25Index:
    """In-memory BM25 index built from chunk content."""

    def __init__(self) -> None:
        self._corpus: list[list[str]] = []
        self._chunk_ids: list[int] = []
        self._bm25: BM25Okapi | None = None

    def build(self, chunk_ids: list[int], texts: list[str]) -> None:
        self._chunk_ids = list(chunk_ids)
        self._corpus = [tokenize(t) for t in texts]
        if self._corpus:
            self._bm25 = BM25Okapi(self._corpus)
        else:
            self._bm25 = None

    def search(self, query: str, top_k: int = 20) -> list[BM25SearchResult]:
        if self._bm25 is None or not self._chunk_ids:
            return []
        query_tokens = tokenize(query)
        if not query_tokens:
            return []
        scores = self._bm25.get_scores(query_tokens)
        scored = [(self._chunk_ids[i], float(scores[i])) for i in range(len(scores))]
        scored.sort(key=lambda x: x[1], reverse=True)
        return [
            BM25SearchResult(chunk_id=cid, score=score)
            for cid, score in scored[:top_k]
            if score > 0
        ]

    @property
    def size(self) -> int:
        return len(self._chunk_ids)

    def add_chunks(self, chunk_ids: list[int], texts: list[str]) -> None:
        self._chunk_ids.extend(chunk_ids)
        self._corpus.extend(tokenize(t) for t in texts)
        if self._corpus:
            self._bm25 = BM25Okapi(self._corpus)

    def remove_chunks(self, chunk_ids_to_remove: set[int]) -> None:
        pairs = [
            (cid, tokens)
            for cid, tokens in zip(self._chunk_ids, self._corpus)
            if cid not in chunk_ids_to_remove
        ]
        if pairs:
            new_ids, new_corpus = zip(*pairs)
            self._chunk_ids = list(new_ids)
            self._corpus = list(new_corpus)
            self._bm25 = BM25Okapi(self._corpus)
        else:
            self._chunk_ids = []
            self._corpus = []
            self._bm25 = None
