"""Multi-signal query engine combining BM25, symbol search, and graph expansion."""

from __future__ import annotations

from dataclasses import replace

from ..indexer.bm25_index import BM25Index
from ..indexer.graph import CodeGraph
from ..intent import QueryIntent, classify_intent, intent_top_k
from ..policy import RetrievalPolicy
from ..retrieval_metrics import log_retrieval_event
from ..store.database import Database
from ..store.models import ChunkSearchResult
from .ranker import apply_path_penalties, pack_within_budget, reciprocal_rank_fusion
from .search_outcome import SearchOutcome


class QueryEngine:
    def __init__(self, db: Database, bm25: BM25Index, graph: CodeGraph):
        self._db = db
        self._bm25 = bm25
        self._graph = graph

    def search(
        self,
        query: str,
        max_tokens: int | None = None,
        top_k: int | None = None,
        policy: RetrievalPolicy | None = None,
        intent_override: QueryIntent | None = None,
        exclude_chunk_ids: set[int] | None = None,
        exclude_seen: bool = True,
        skip_metrics: bool = False,
        workspace_key: str | None = None,
    ) -> SearchOutcome:
        pol = policy or RetrievalPolicy()
        budget = max_tokens if max_tokens is not None else pol.default_max_tokens
        tk = top_k if top_k is not None else pol.top_k
        intent = intent_override or classify_intent(query)
        effective_k = intent_top_k(intent, tk)

        bm25_results = self._search_bm25(query, effective_k)
        symbol_results = self._search_symbols(query, effective_k)
        graph_results = self._expand_graph(
            bm25_results + symbol_results, effective_k, pol.graph_expansion_depth,
        )
        fused = reciprocal_rank_fusion(
            [bm25_results, symbol_results, graph_results], k=pol.rrf_k,
        )
        fused = apply_path_penalties(fused, pol)

        excl = exclude_chunk_ids or set()
        repeated_in_index = 0
        annotated: list[ChunkSearchResult] = []
        for r in fused:
            cid = r.chunk.id
            is_new = cid is None or cid not in excl
            if not is_new:
                repeated_in_index += 1
            annotated.append(replace(r, is_new=is_new))

        if exclude_seen:
            candidates = [r for r in annotated if r.is_new]
        else:
            candidates = annotated

        skipped_seen = repeated_in_index if exclude_seen else 0
        packed = pack_within_budget(candidates, budget)
        new_count = sum(1 for r in packed if r.is_new)
        total_tok = sum(r.chunk.token_count for r in packed)

        if pol.metrics_log_enabled and not skip_metrics:
            log_retrieval_event(
                query_len=len(query),
                intent=intent.value,
                chunk_count=len(packed),
                token_estimate=total_tok,
                workspace=workspace_key,
                extra={
                    "skipped_seen": skipped_seen,
                    "effective_k": effective_k,
                },
            )

        return SearchOutcome(
            results=packed,
            intent=intent.value,
            skipped_seen_count=skipped_seen,
            new_chunk_count=new_count,
            repeated_in_index_count=repeated_in_index,
            total_tokens=total_tok,
        )

    def find_symbol(self, name: str) -> list[ChunkSearchResult]:
        symbols = self._db.find_symbols_by_name(name)
        results: list[ChunkSearchResult] = []
        for sym in symbols:
            if sym.file_id is None:
                continue
            file_rec = self._db.get_file_by_id(sym.file_id)
            if file_rec is None:
                continue
            chunks = self._db.get_chunks_by_file(sym.file_id)
            for chunk in chunks:
                if chunk.symbol_name and name.lower() in chunk.symbol_name.lower():
                    results.append(ChunkSearchResult(
                        chunk=chunk, file_path=file_rec.path,
                        workspace=file_rec.workspace, score=1.0,
                        match_source="symbol"))
        return results

    def get_dependencies(self, symbol_name: str, max_depth: int = 2) -> list[ChunkSearchResult]:
        symbol_ids = self._graph.find_symbol_ids_by_name(symbol_name)
        if not symbol_ids:
            return self.find_symbol(symbol_name)

        neighbor_ids: set[int] = set()
        for sid in symbol_ids:
            for n in self._graph.get_neighbors(sid, max_depth=max_depth):
                neighbor_ids.add(n.symbol_id)

        results: list[ChunkSearchResult] = []
        seen_chunks: set[int] = set()

        for sym in self._db.find_symbols_by_name(symbol_name):
            self._add_symbol_chunks(sym.file_id, sym.name, results, seen_chunks, "symbol")

        all_files = self._db.list_files()
        for f in all_files:
            if f.id is None:
                continue
            for s in self._db.get_symbols_by_file(f.id):
                if s.id in neighbor_ids:
                    self._add_symbol_chunks(f.id, s.name, results, seen_chunks, "graph")
        return results

    def get_file_summary(self, file_path: str) -> dict | None:
        for f in self._db.list_files():
            if f.path == file_path or f.path.endswith(file_path):
                if f.id is None:
                    continue
                symbols = self._db.get_symbols_by_file(f.id)
                return {
                    "file": f.path,
                    "language": f.language,
                    "line_count": f.line_count,
                    "symbols": [
                        {"name": s.name, "kind": s.kind,
                         "lines": "{}-{}".format(s.start_line, s.end_line),
                         "signature": s.signature}
                        for s in symbols
                    ],
                }
        return None

    def _search_bm25(self, query: str, top_k: int) -> list[ChunkSearchResult]:
        results: list[ChunkSearchResult] = []
        for hit in self._bm25.search(query, top_k=top_k):
            chunk = self._db.get_chunk_by_id(hit.chunk_id)
            if chunk is None:
                continue
            file_rec = self._db.get_file_by_id(chunk.file_id)
            if file_rec is None:
                continue
            results.append(ChunkSearchResult(
                chunk=chunk, file_path=file_rec.path,
                workspace=file_rec.workspace, score=hit.score,
                match_source="bm25"))
        return results

    def _search_symbols(self, query: str, top_k: int) -> list[ChunkSearchResult]:
        results: list[ChunkSearchResult] = []
        seen: set[int] = set()
        for word in query.split():
            if len(word) < 2:
                continue
            for chunk in self._db.search_chunks_by_symbol(word):
                if chunk.id in seen:
                    continue
                seen.add(chunk.id)
                file_rec = self._db.get_file_by_id(chunk.file_id)
                if file_rec is None:
                    continue
                results.append(ChunkSearchResult(
                    chunk=chunk, file_path=file_rec.path,
                    workspace=file_rec.workspace, score=0.5,
                    match_source="symbol"))
                if len(results) >= top_k:
                    return results
        return results

    def _expand_graph(
        self, seed_results: list[ChunkSearchResult], top_k: int,
        max_depth: int = 1,
    ) -> list[ChunkSearchResult]:
        seed_names: set[str] = set()
        for r in seed_results:
            if r.chunk.symbol_name:
                seed_names.add(r.chunk.symbol_name)

        expanded_ids: set[int] = set()
        for name in seed_names:
            for sid in self._graph.find_symbol_ids_by_name(name):
                for neighbor in self._graph.get_neighbors(sid, max_depth=max_depth):
                    expanded_ids.add(neighbor.symbol_id)

        results: list[ChunkSearchResult] = []
        seen_chunks: set[int] = set()
        for f in self._db.list_files():
            if f.id is None:
                continue
            for s in self._db.get_symbols_by_file(f.id):
                if s.id in expanded_ids:
                    for chunk in self._db.get_chunks_by_file(f.id):
                        if chunk.id not in seen_chunks and chunk.symbol_name and s.name in chunk.symbol_name:
                            seen_chunks.add(chunk.id)
                            results.append(ChunkSearchResult(
                                chunk=chunk, file_path=f.path,
                                workspace=f.workspace, score=0.3,
                                match_source="graph"))
                            if len(results) >= top_k:
                                return results
        return results

    def _add_symbol_chunks(
        self, file_id, symbol_name, results, seen, source,
    ) -> None:
        if file_id is None:
            return
        file_rec = self._db.get_file_by_id(file_id)
        if file_rec is None:
            return
        for chunk in self._db.get_chunks_by_file(file_id):
            if chunk.id not in seen and chunk.symbol_name and symbol_name.lower() in chunk.symbol_name.lower():
                seen.add(chunk.id)
                results.append(ChunkSearchResult(
                    chunk=chunk, file_path=file_rec.path,
                    workspace=file_rec.workspace, score=0.8,
                    match_source=source))
