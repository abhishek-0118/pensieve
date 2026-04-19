"""Persistent workspace memory for LLM-consumable facts and retrieval tuning."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Generator


MEMORY_DB = "memory.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_entries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace    TEXT NOT NULL,
    scope        TEXT NOT NULL DEFAULT '',
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    confidence   REAL NOT NULL DEFAULT 1.0,
    source       TEXT NOT NULL DEFAULT 'user_explicit',
    updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_ws ON memory_entries(workspace);
CREATE INDEX IF NOT EXISTS idx_memory_key ON memory_entries(workspace, key);
"""


@dataclass
class MemoryEntry:
    id: int | None
    workspace: str
    scope: str
    key: str
    value: str
    confidence: float
    source: str
    updated_at: float


class MemoryStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._path = db_path
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Cursor, None, None]:
        cur = self._conn.cursor()
        try:
            yield cur
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def set(
        self,
        workspace: str,
        key: str,
        value: str,
        *,
        scope: str = "",
        confidence: float = 1.0,
        source: str = "user_explicit",
    ) -> int:
        now = time.time()
        with self.transaction() as cur:
            cur.execute(
                "DELETE FROM memory_entries WHERE workspace=? AND key=?",
                (workspace, key),
            )
            cur.execute(
                """INSERT INTO memory_entries
                   (workspace, scope, key, value, confidence, source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (workspace, scope, key, value, confidence, source, now),
            )
            return int(cur.lastrowid)

    def get(self, workspace: str, key: str) -> MemoryEntry | None:
        cur = self._conn.execute(
            "SELECT id, workspace, scope, key, value, confidence, source, updated_at "
            "FROM memory_entries WHERE workspace=? AND key=? ORDER BY updated_at DESC LIMIT 1",
            (workspace, key),
        )
        row = cur.fetchone()
        return self._row_to_entry(row) if row else None

    def list_keys(
        self,
        workspace: str,
        *,
        prefix: str = "",
        limit: int = 100,
    ) -> list[MemoryEntry]:
        if prefix:
            cur = self._conn.execute(
                "SELECT id, workspace, scope, key, value, confidence, source, updated_at "
                "FROM memory_entries WHERE workspace=? AND key LIKE ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (workspace, prefix + "%", limit),
            )
        else:
            cur = self._conn.execute(
                "SELECT id, workspace, scope, key, value, confidence, source, updated_at "
                "FROM memory_entries WHERE workspace=? ORDER BY updated_at DESC LIMIT ?",
                (workspace, limit),
            )
        return [self._row_to_entry(r) for r in cur.fetchall()]

    def delete_all(self, workspace: str | None = None) -> int:
        with self.transaction() as cur:
            if workspace:
                cur.execute("DELETE FROM memory_entries WHERE workspace=?", (workspace,))
            else:
                cur.execute("DELETE FROM memory_entries")
            return cur.rowcount

    @staticmethod
    def _row_to_entry(row: tuple) -> MemoryEntry:
        return MemoryEntry(
            id=row[0],
            workspace=row[1],
            scope=row[2],
            key=row[3],
            value=row[4],
            confidence=row[5],
            source=row[6],
            updated_at=row[7],
        )
