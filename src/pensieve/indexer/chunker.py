"""Code chunking by symbol boundaries using tree-sitter parse results."""

from __future__ import annotations

from dataclasses import dataclass

from ..utils.tokens import count_tokens
from .parser import ParsedSymbol


@dataclass
class CodeChunk:
    start_line: int
    end_line: int
    content: str
    symbol_name: str | None
    symbol_type: str | None
    token_count: int


def chunk_file(
    source: str,
    symbols: list[ParsedSymbol],
    max_chunk_lines: int = 80,
) -> list[CodeChunk]:
    lines = source.split("\n")
    total_lines = len(lines)

    if not symbols:
        return _chunk_plain(lines, max_chunk_lines)

    sorted_syms = sorted(symbols, key=lambda s: s.start_line)
    chunks: list[CodeChunk] = []
    covered_to = 0

    for sym in sorted_syms:
        sym_start = max(sym.start_line - 1, 0)
        sym_end = min(sym.end_line, total_lines)

        if sym.kind == "import":
            continue

        if sym_start > covered_to:
            gap_content = "\n".join(lines[covered_to:sym_start])
            if gap_content.strip():
                chunks.append(CodeChunk(
                    start_line=covered_to + 1, end_line=sym_start,
                    content=gap_content, symbol_name=None,
                    symbol_type=None, token_count=count_tokens(gap_content)))

        sym_lines = lines[sym_start:sym_end]
        sym_content = "\n".join(sym_lines)

        if len(sym_lines) > max_chunk_lines:
            chunks.extend(_split_large_symbol(
                sym_lines, sym_start, sym.name, sym.kind, max_chunk_lines))
        else:
            chunks.append(CodeChunk(
                start_line=sym_start + 1, end_line=sym_end,
                content=sym_content, symbol_name=sym.name,
                symbol_type=sym.kind, token_count=count_tokens(sym_content)))

        covered_to = max(covered_to, sym_end)

    if covered_to < total_lines:
        tail_content = "\n".join(lines[covered_to:])
        if tail_content.strip():
            chunks.append(CodeChunk(
                start_line=covered_to + 1, end_line=total_lines,
                content=tail_content, symbol_name=None,
                symbol_type=None, token_count=count_tokens(tail_content)))

    _collect_imports(lines, sorted_syms, chunks)
    return chunks


def _collect_imports(
    lines: list[str],
    symbols: list[ParsedSymbol],
    chunks: list[CodeChunk],
) -> None:
    import_syms = [s for s in symbols if s.kind == "import"]
    if not import_syms:
        return
    import_lines = []
    for s in import_syms:
        import_lines.extend(lines[s.start_line - 1:s.end_line])
    content = "\n".join(import_lines)
    if content.strip():
        chunks.insert(0, CodeChunk(
            start_line=import_syms[0].start_line,
            end_line=import_syms[-1].end_line,
            content=content, symbol_name="<imports>",
            symbol_type="import", token_count=count_tokens(content)))


def _split_large_symbol(
    sym_lines: list[str], base_offset: int,
    name: str, kind: str, max_lines: int,
) -> list[CodeChunk]:
    chunks = []
    for i in range(0, len(sym_lines), max_lines):
        batch = sym_lines[i:i + max_lines]
        content = "\n".join(batch)
        part_label = name if i == 0 else "{} (part {})".format(name, i // max_lines + 1)
        chunks.append(CodeChunk(
            start_line=base_offset + i + 1,
            end_line=base_offset + i + len(batch),
            content=content, symbol_name=part_label,
            symbol_type=kind, token_count=count_tokens(content)))
    return chunks


def _chunk_plain(lines: list[str], max_chunk_lines: int) -> list[CodeChunk]:
    chunks = []
    for i in range(0, len(lines), max_chunk_lines):
        batch = lines[i:i + max_chunk_lines]
        content = "\n".join(batch)
        if content.strip():
            chunks.append(CodeChunk(
                start_line=i + 1, end_line=i + len(batch),
                content=content, symbol_name=None,
                symbol_type=None, token_count=count_tokens(content)))
    return chunks
