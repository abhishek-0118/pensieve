"""SQLite database layer for the Pensieve index."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from .models import Chunk, Edge, FileRecord, Symbol

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    path         TEXT    NOT NULL,
    workspace    TEXT    NOT NULL,
    content_hash TEXT    NOT NULL,
    language     TEXT,
    line_count   INTEGER NOT NULL DEFAULT 0,
    last_indexed TEXT    NOT NULL,
    UNIQUE(workspace, path)
);

CREATE TABLE IF NOT EXISTS symbols (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id    INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    name       TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    start_line INTEGER NOT NULL,
    end_line   INTEGER NOT NULL,
    signature  TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id     INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    start_line  INTEGER NOT NULL,
    end_line    INTEGER NOT NULL,
    content     TEXT    NOT NULL,
    symbol_name TEXT,
    symbol_type TEXT,
    token_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS edges (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    source_symbol_id INTEGER NOT NULL REFERENCES symbols(id) ON DELETE CASCADE,
    target_symbol_id INTEGER NOT NULL REFERENCES symbols(id) ON DELETE CASCADE,
    edge_type        TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_files_workspace    ON files(workspace);
CREATE INDEX IF NOT EXISTS idx_files_path         ON files(workspace, path);
CREATE INDEX IF NOT EXISTS idx_symbols_file       ON symbols(file_id);
CREATE INDEX IF NOT EXISTS idx_symbols_name       ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_symbols_kind       ON symbols(kind);
CREATE INDEX IF NOT EXISTS idx_chunks_file        ON chunks(file_id);
CREATE INDEX IF NOT EXISTS idx_chunks_symbol_name ON chunks(symbol_name);
CREATE INDEX IF NOT EXISTS idx_edges_source       ON edges(source_symbol_id);
CREATE INDEX IF NOT EXISTS idx_edges_target       ON edges(target_symbol_id);
CREATE INDEX IF NOT EXISTS idx_edges_type         ON edges(edge_type);
"""


class Database:
    def __init__(self, db_path: Path):
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(SCHEMA_SQL)
        cur = self._conn.execute("SELECT value FROM meta WHERE key='schema_version'")
        row = cur.fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Cursor, None, None]:
        cur = self._conn.cursor()
        try:
            yield cur
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def close(self) -> None:
        self._conn.close()

    @property
    def db_path(self) -> Path:
        return self._db_path

    # -- Meta (key-value, arbitrary workspace-level keys) --

    def get_meta(self, key: str) -> str | None:
        cur = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,))
        row = cur.fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    # -- Files --

    def upsert_file(self, f: FileRecord) -> int:
        with self.transaction() as cur:
            cur.execute(
                """INSERT INTO files (path, workspace, content_hash, language, line_count, last_indexed)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(workspace, path)
                   DO UPDATE SET content_hash=excluded.content_hash,
                                 language=excluded.language,
                                 line_count=excluded.line_count,
                                 last_indexed=excluded.last_indexed
                   RETURNING id""",
                (f.path, f.workspace, f.content_hash, f.language, f.line_count, f.last_indexed),
            )
            return cur.fetchone()[0]

    def get_file(self, workspace: str, path: str) -> FileRecord | None:
        cur = self._conn.execute(
            "SELECT id, path, workspace, content_hash, language, line_count, last_indexed "
            "FROM files WHERE workspace=? AND path=?", (workspace, path))
        row = cur.fetchone()
        return FileRecord.from_row(row) if row else None

    def get_file_by_id(self, file_id: int) -> FileRecord | None:
        cur = self._conn.execute(
            "SELECT id, path, workspace, content_hash, language, line_count, last_indexed "
            "FROM files WHERE id=?", (file_id,))
        row = cur.fetchone()
        return FileRecord.from_row(row) if row else None

    def list_files(self, workspace: str | None = None) -> list[FileRecord]:
        if workspace:
            cur = self._conn.execute(
                "SELECT id, path, workspace, content_hash, language, line_count, last_indexed "
                "FROM files WHERE workspace=? ORDER BY path", (workspace,))
        else:
            cur = self._conn.execute(
                "SELECT id, path, workspace, content_hash, language, line_count, last_indexed "
                "FROM files ORDER BY workspace, path")
        return [FileRecord.from_row(r) for r in cur.fetchall()]

    def delete_file(self, file_id: int) -> None:
        with self.transaction() as cur:
            cur.execute("DELETE FROM files WHERE id=?", (file_id,))

    # -- Symbols --

    def insert_symbols(self, symbols: list[Symbol]) -> list[int]:
        ids = []
        with self.transaction() as cur:
            for s in symbols:
                cur.execute(
                    "INSERT INTO symbols (file_id, name, kind, start_line, end_line, signature) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (s.file_id, s.name, s.kind, s.start_line, s.end_line, s.signature))
                ids.append(cur.lastrowid)
        return ids

    def get_symbols_by_file(self, file_id: int) -> list[Symbol]:
        cur = self._conn.execute(
            "SELECT id, file_id, name, kind, start_line, end_line, signature "
            "FROM symbols WHERE file_id=? ORDER BY start_line", (file_id,))
        return [Symbol.from_row(r) for r in cur.fetchall()]

    def find_symbols_by_name(self, name: str, exact: bool = False) -> list[Symbol]:
        if exact:
            cur = self._conn.execute(
                "SELECT id, file_id, name, kind, start_line, end_line, signature "
                "FROM symbols WHERE name=?", (name,))
        else:
            cur = self._conn.execute(
                "SELECT id, file_id, name, kind, start_line, end_line, signature "
                "FROM symbols WHERE name LIKE ?", ("%" + name + "%",))
        return [Symbol.from_row(r) for r in cur.fetchall()]

    def delete_symbols_by_file(self, file_id: int) -> None:
        with self.transaction() as cur:
            cur.execute("DELETE FROM symbols WHERE file_id=?", (file_id,))

    # -- Chunks --

    def insert_chunks(self, chunks: list[Chunk]) -> list[int]:
        ids = []
        with self.transaction() as cur:
            for c in chunks:
                cur.execute(
                    "INSERT INTO chunks (file_id, start_line, end_line, content, "
                    "symbol_name, symbol_type, token_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (c.file_id, c.start_line, c.end_line, c.content,
                     c.symbol_name, c.symbol_type, c.token_count))
                ids.append(cur.lastrowid)
        return ids

    def get_chunks_by_file(self, file_id: int) -> list[Chunk]:
        cur = self._conn.execute(
            "SELECT id, file_id, start_line, end_line, content, symbol_name, "
            "symbol_type, token_count FROM chunks WHERE file_id=? ORDER BY start_line",
            (file_id,))
        return [Chunk.from_row(r) for r in cur.fetchall()]

    def get_all_chunks(self, workspace: str | None = None) -> list[Chunk]:
        if workspace:
            cur = self._conn.execute(
                "SELECT c.id, c.file_id, c.start_line, c.end_line, c.content, "
                "c.symbol_name, c.symbol_type, c.token_count "
                "FROM chunks c JOIN files f ON c.file_id=f.id "
                "WHERE f.workspace=? ORDER BY c.id", (workspace,))
        else:
            cur = self._conn.execute(
                "SELECT id, file_id, start_line, end_line, content, "
                "symbol_name, symbol_type, token_count FROM chunks ORDER BY id")
        return [Chunk.from_row(r) for r in cur.fetchall()]

    def get_chunk_by_id(self, chunk_id: int) -> Chunk | None:
        cur = self._conn.execute(
            "SELECT id, file_id, start_line, end_line, content, symbol_name, "
            "symbol_type, token_count FROM chunks WHERE id=?", (chunk_id,))
        row = cur.fetchone()
        return Chunk.from_row(row) if row else None

    def search_chunks_by_symbol(self, name: str) -> list[Chunk]:
        cur = self._conn.execute(
            "SELECT id, file_id, start_line, end_line, content, symbol_name, "
            "symbol_type, token_count FROM chunks WHERE symbol_name LIKE ?",
            ("%" + name + "%",))
        return [Chunk.from_row(r) for r in cur.fetchall()]

    def delete_chunks_by_file(self, file_id: int) -> None:
        with self.transaction() as cur:
            cur.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))

    # -- Edges --

    def insert_edges(self, edges: list[Edge]) -> list[int]:
        ids = []
        with self.transaction() as cur:
            for e in edges:
                cur.execute(
                    "INSERT INTO edges (source_symbol_id, target_symbol_id, edge_type) "
                    "VALUES (?, ?, ?)",
                    (e.source_symbol_id, e.target_symbol_id, e.edge_type))
                ids.append(cur.lastrowid)
        return ids

    def get_edges_from(self, symbol_id: int) -> list[Edge]:
        cur = self._conn.execute(
            "SELECT id, source_symbol_id, target_symbol_id, edge_type "
            "FROM edges WHERE source_symbol_id=?", (symbol_id,))
        return [Edge.from_row(r) for r in cur.fetchall()]

    def get_edges_to(self, symbol_id: int) -> list[Edge]:
        cur = self._conn.execute(
            "SELECT id, source_symbol_id, target_symbol_id, edge_type "
            "FROM edges WHERE target_symbol_id=?", (symbol_id,))
        return [Edge.from_row(r) for r in cur.fetchall()]

    def delete_edges_by_file(self, file_id: int) -> None:
        with self.transaction() as cur:
            cur.execute(
                "DELETE FROM edges WHERE source_symbol_id IN "
                "(SELECT id FROM symbols WHERE file_id=?) "
                "OR target_symbol_id IN "
                "(SELECT id FROM symbols WHERE file_id=?)",
                (file_id, file_id))

    # -- Cleanup for re-indexing --

    def clear_file_data(self, file_id: int) -> None:
        self.delete_edges_by_file(file_id)
        self.delete_chunks_by_file(file_id)
        self.delete_symbols_by_file(file_id)

    # -- Stats --

    def stats(self, workspace: str | None = None) -> dict:
        def _count(table, where="", params=()):
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM " + table + " " + where, params)
            return cur.fetchone()[0]

        if workspace:
            file_count = _count("files", "WHERE workspace=?", (workspace,))
            fq = "SELECT id FROM files WHERE workspace=?"
            sym_count = _count("symbols", "WHERE file_id IN (" + fq + ")", (workspace,))
            chunk_count = _count("chunks", "WHERE file_id IN (" + fq + ")", (workspace,))
            edge_count = _count(
                "edges",
                "WHERE source_symbol_id IN (SELECT id FROM symbols WHERE file_id IN (" + fq + "))",
                (workspace,))
        else:
            file_count = _count("files")
            sym_count = _count("symbols")
            chunk_count = _count("chunks")
            edge_count = _count("edges")

        return {
            "files": file_count,
            "symbols": sym_count,
            "chunks": chunk_count,
            "edges": edge_count,
        }
