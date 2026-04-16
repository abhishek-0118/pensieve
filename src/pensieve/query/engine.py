"""Multi-signal query engine combining BM25, symbol search, and graph expansion."""

from __future__ import annotations

from ..indexer.bm25_index import BM25Index
from ..indexer.graph import CodeGraph
from ..store.database import Database
from ..store.models import ChunkSearchResult
from .ranker import pack_within_budget, reciprocal_rank_fusion


class QueryEngine:
    def __init__(self, db: Database, bm25: BM25Index, graph: CodeGraph):
        self._db = db
        self._bm25 = bm25
        self._graph = graph

    def search(
        self, query: str, max_tokens: int = 4000, top_k: int = 20,
    ) -> list[ChunkSearchResult]:
        bm25_results = self._search_bm25(query, top_k)
        symbol_results = self._search_symbols(query, top_k)
        graph_results = self._expand_graph(bm25_results + symbol_results, top_k)
        fused = reciprocal_rank_fusion([bm25_results, symbol_results, graph_results])
        return pack_within_budget(fused, max_tokens)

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
    ) -> list[ChunkSearchResult]:
        seed_names: set[str] = set()
        for r in seed_results:
            if r.chunk.symbol_name:
                seed_names.add(r.chunk.symbol_name)

        expanded_ids: set[int] = set()
        for name in seed_names:
            for sid in self._graph.find_symbol_ids_by_name(name):
                for neighbor in self._graph.get_neighbors(sid, max_depth=1):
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
