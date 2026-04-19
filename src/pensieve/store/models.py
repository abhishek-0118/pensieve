"""Data models for the Pensieve index store."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FileRecord:
    id: int | None
    path: str
    workspace: str
    content_hash: str
    language: str | None
    line_count: int
    last_indexed: str

    @classmethod
    def from_row(cls, row: tuple) -> FileRecord:
        return cls(id=row[0], path=row[1], workspace=row[2],
                   content_hash=row[3], language=row[4],
                   line_count=row[5], last_indexed=row[6])


@dataclass
class Symbol:
    id: int | None
    file_id: int
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str

    @classmethod
    def from_row(cls, row: tuple) -> Symbol:
        return cls(id=row[0], file_id=row[1], name=row[2],
                   kind=row[3], start_line=row[4], end_line=row[5],
                   signature=row[6])


@dataclass
class Chunk:
    id: int | None
    file_id: int
    start_line: int
    end_line: int
    content: str
    symbol_name: str | None
    symbol_type: str | None
    token_count: int

    @classmethod
    def from_row(cls, row: tuple) -> Chunk:
        return cls(id=row[0], file_id=row[1], start_line=row[2],
                   end_line=row[3], content=row[4], symbol_name=row[5],
                   symbol_type=row[6], token_count=row[7])


@dataclass
class Edge:
    id: int | None
    source_symbol_id: int
    target_symbol_id: int
    edge_type: str

    @classmethod
    def from_row(cls, row: tuple) -> Edge:
        return cls(id=row[0], source_symbol_id=row[1],
                   target_symbol_id=row[2], edge_type=row[3])


@dataclass
class ChunkSearchResult:
    chunk: Chunk
    file_path: str
    workspace: str
    score: float = 0.0
    match_source: str = ""
    is_new: bool = True

    @property
    def display(self) -> str:
        header = "# {}:{}-{}".format(self.file_path, self.chunk.start_line, self.chunk.end_line)
        if self.chunk.symbol_name:
            header += " ({}: {})".format(self.chunk.symbol_type, self.chunk.symbol_name)
        return header + "\n" + self.chunk.content
