"""Indexing pipeline: orchestrates parsing, chunking, BM25, graph, and storage."""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from ..config import (
    WorkspaceConfig, detect_language, should_ignore_path, SUPPORTED_EXTENSIONS,
)
from ..store.database import Database
from ..store.models import Chunk, Edge, FileRecord, Symbol
from ..utils.languages import has_treesitter_support
from .bm25_index import BM25Index
from .chunker import chunk_file
from .graph import CodeGraph
from .parser import ParseResult, parse_file

logger = logging.getLogger("pensieve.pipeline")


class IndexPipeline:
    def __init__(
        self, workspace: WorkspaceConfig, db: Database,
        bm25: BM25Index, graph: CodeGraph, max_chunk_lines: int = 80,
    ):
        self.workspace = workspace
        self.db = db
        self.bm25 = bm25
        self.graph = graph
        self.max_chunk_lines = max_chunk_lines

    def full_index(self) -> dict:
        start = time.time()
        stats = {"files": 0, "chunks": 0, "symbols": 0, "errors": 0, "skipped": 0, "pruned": 0}

        stats["pruned"] = self._prune_deleted_files()

        source_files = self._collect_files()
        logger.info("Found %d files to index in %s", len(source_files), self.workspace.root)

        for file_path in source_files:
            try:
                result = self._index_file(file_path)
                if result:
                    stats["files"] += 1
                    stats["chunks"] += result["chunks"]
                    stats["symbols"] += result["symbols"]
                else:
                    stats["skipped"] += 1
            except Exception:
                logger.exception("Error indexing %s", file_path)
                stats["errors"] += 1

        self._rebuild_bm25()
        self.graph.build_from_db(self.db)
        self._bump_index_epoch()

        elapsed = time.time() - start
        stats["elapsed_seconds"] = round(elapsed, 2)
        logger.info(
            "Full index complete: %d files, %d chunks, %d symbols, %d pruned in %.1fs",
            stats["files"], stats["chunks"], stats["symbols"], stats["pruned"], elapsed)
        return stats

    def index_single_file(self, file_path: Path) -> dict | None:
        try:
            result = self._index_file(file_path)
            if result:
                self._rebuild_bm25()
                self.graph.build_from_db(self.db)
                self._bump_index_epoch()
            return result
        except Exception:
            logger.exception("Error indexing %s", file_path)
            return None

    def remove_file(self, file_path: Path) -> None:
        rel_path = str(file_path.relative_to(self.workspace.root))
        ws = str(self.workspace.root)
        file_rec = self.db.get_file(ws, rel_path)
        if file_rec and file_rec.id is not None:
            self.db.clear_file_data(file_rec.id)
            self.db.delete_file(file_rec.id)
            self._rebuild_bm25()
            self.graph.build_from_db(self.db)
            self._bump_index_epoch()
            logger.info("Removed %s from index", rel_path)

    def index_paths_batch(self, paths: list[Path]) -> dict:
        """Index many paths with a single BM25/graph rebuild."""
        stats = {"indexed": 0, "skipped": 0, "errors": 0}
        for file_path in paths:
            try:
                if not file_path.is_file():
                    continue
                if file_path.suffix not in SUPPORTED_EXTENSIONS or should_ignore_path(
                    file_path, self.workspace,
                ):
                    continue
                result = self._index_file(file_path)
                if result:
                    stats["indexed"] += 1
                else:
                    stats["skipped"] += 1
            except Exception:
                logger.exception("Error indexing %s", file_path)
                stats["errors"] += 1
        if stats["indexed"] or stats["errors"]:
            self._rebuild_bm25()
            self.graph.build_from_db(self.db)
            self._bump_index_epoch()
        return stats

    def sync_git(self) -> dict:
        """Re-index files changed between stored last_git_head and current HEAD."""
        from ..git_ops import git_diff_name_only, git_head

        root = self.workspace.root
        new = git_head(root)
        if not new:
            return {"ok": False, "error": "not a git repository or git failed"}

        old = self.db.get_meta("last_git_head")
        if old is None:
            out = self.full_index()
            self.db.set_meta("last_git_head", new)
            return {"ok": True, "mode": "initial_full", **out}

        if old == new:
            return {"ok": True, "mode": "noop", "message": "HEAD unchanged"}

        paths = git_diff_name_only(root, old, new)
        st = self.index_paths_batch(paths)
        self.db.set_meta("last_git_head", new)
        self.prune()
        return {"ok": True, "mode": "git_diff", "diff_paths": len(paths), **st}

    def _bump_index_epoch(self) -> None:
        self.db.set_meta("index_epoch", str(time.time()))

    def _index_file(self, file_path: Path) -> dict | None:
        rel_path = str(file_path.relative_to(self.workspace.root))
        ws = str(self.workspace.root)

        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except (OSError, UnicodeDecodeError):
            return None

        content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]

        existing = self.db.get_file(ws, rel_path)
        if existing and existing.content_hash == content_hash:
            return None

        lang = detect_language(file_path)
        line_count = len(content.split("\n"))

        now = datetime.now(timezone.utc).isoformat()
        file_rec = FileRecord(
            id=None, path=rel_path, workspace=ws,
            content_hash=content_hash, language=lang,
            line_count=line_count, last_indexed=now)
        file_id = self.db.upsert_file(file_rec)
        self.db.clear_file_data(file_id)

        parse_result: ParseResult | None = None
        if lang and has_treesitter_support(lang):
            parse_result = parse_file(file_path, lang)

        symbols_to_store: list[Symbol] = []
        if parse_result:
            for ps in parse_result.symbols:
                symbols_to_store.append(Symbol(
                    id=None, file_id=file_id, name=ps.name,
                    kind=ps.kind, start_line=ps.start_line,
                    end_line=ps.end_line, signature=ps.signature))

        symbol_ids = self.db.insert_symbols(symbols_to_store)
        name_to_id = {s.name: sid for s, sid in zip(symbols_to_store, symbol_ids)}

        parsed_symbols = parse_result.symbols if parse_result else []
        code_chunks = chunk_file(content, parsed_symbols, self.max_chunk_lines)

        chunks_to_store: list[Chunk] = []
        for cc in code_chunks:
            chunks_to_store.append(Chunk(
                id=None, file_id=file_id,
                start_line=cc.start_line, end_line=cc.end_line,
                content=cc.content, symbol_name=cc.symbol_name,
                symbol_type=cc.symbol_type, token_count=cc.token_count))
        self.db.insert_chunks(chunks_to_store)

        if parse_result:
            edges_to_store: list[Edge] = []
            for rel in parse_result.relations:
                src_id = name_to_id.get(rel.source_name)
                tgt_id = name_to_id.get(rel.target_name)
                if src_id and tgt_id:
                    edges_to_store.append(Edge(
                        id=None, source_symbol_id=src_id,
                        target_symbol_id=tgt_id, edge_type=rel.edge_type))
            if edges_to_store:
                self.db.insert_edges(edges_to_store)

        logger.debug("Indexed %s: %d symbols, %d chunks",
                      rel_path, len(symbols_to_store), len(chunks_to_store))
        return {"symbols": len(symbols_to_store), "chunks": len(chunks_to_store)}

    def prune(self) -> int:
        """Remove all indexed files that no longer exist on disk."""
        count = self._prune_deleted_files()
        if count > 0:
            self._rebuild_bm25()
            self.graph.build_from_db(self.db)
            self._bump_index_epoch()
        return count

    def _prune_deleted_files(self) -> int:
        """Walk the index and remove entries for files that no longer exist on disk."""
        ws = str(self.workspace.root)
        indexed_files = self.db.list_files(ws)
        pruned = 0
        for f in indexed_files:
            full_path = self.workspace.root / f.path
            if not full_path.exists():
                if f.id is not None:
                    self.db.clear_file_data(f.id)
                    self.db.delete_file(f.id)
                    logger.info("Pruned deleted file from index: %s", f.path)
                    pruned += 1
        return pruned

    def _collect_files(self) -> list[Path]:
        files: list[Path] = []
        for p in self.workspace.root.rglob("*"):
            if p.is_file() and p.suffix in SUPPORTED_EXTENSIONS and not should_ignore_path(p, self.workspace):
                files.append(p)
        files.sort()
        return files

    def _rebuild_bm25(self) -> None:
        chunks = self.db.get_all_chunks(str(self.workspace.root))
        chunk_ids = [c.id for c in chunks if c.id is not None]
        texts = [c.content for c in chunks]
        self.bm25.build(chunk_ids, texts)
