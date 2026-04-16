"""MCP server exposing Pensieve code intelligence tools via stdio transport."""

from __future__ import annotations

import json
import logging

from mcp.server.fastmcp import FastMCP

from .config import PensieveConfig, WorkspaceConfig, get_global_config_path
from .indexer.bm25_index import BM25Index
from .indexer.graph import CodeGraph
from .indexer.pipeline import IndexPipeline
from .query.engine import QueryEngine
from .store.database import Database

logger = logging.getLogger("pensieve.server")

mcp = FastMCP(
    "Pensieve",
    instructions=(
        "Pensieve is a local code intelligence server. It pre-indexes your codebases "
        "using BM25 text search, tree-sitter AST parsing, and dependency graphs. "
        "Use its tools to search code, find symbols, explore dependencies, and get "
        "file summaries without sending the entire workspace to the LLM."
    ),
)

_engines: dict[str, QueryEngine] = {}
_pipelines: dict[str, IndexPipeline] = {}
_databases: dict[str, Database] = {}
_bm25s: dict[str, BM25Index] = {}
_graphs: dict[str, CodeGraph] = {}
_initialized = False


def _init() -> None:
    global _initialized
    if _initialized:
        return

    config = PensieveConfig.from_env()
    if not config.workspaces:
        config = PensieveConfig.load(get_global_config_path())

    for ws in config.workspaces:
        _init_workspace(ws, config.max_chunk_lines)

    _initialized = True
    logger.info("Pensieve initialized with %d workspace(s)", len(config.workspaces))


def _init_workspace(ws: WorkspaceConfig, max_chunk_lines: int) -> None:
    ws.ensure_dirs()
    db = Database(ws.db_path)
    bm25 = BM25Index()
    graph = CodeGraph()
    pipeline = IndexPipeline(ws, db, bm25, graph, max_chunk_lines)

    key = str(ws.root)
    _databases[key] = db
    _bm25s[key] = bm25
    _graphs[key] = graph
    _pipelines[key] = pipeline

    stats = db.stats(key)
    if stats["files"] == 0:
        logger.info("No existing index for %s, running full index...", key)
        pipeline.full_index()
    else:
        logger.info("Loaded existing index for %s: %s", key, stats)
        chunks = db.get_all_chunks(key)
        chunk_ids = [c.id for c in chunks if c.id is not None]
        texts = [c.content for c in chunks]
        bm25.build(chunk_ids, texts)
        graph.build_from_db(db)

    _engines[key] = QueryEngine(db, bm25, graph)


def _get_engine(workspace=None):
    _init()
    if workspace:
        for key, eng in _engines.items():
            if workspace in key or key in workspace:
                return eng
    if _engines:
        return next(iter(_engines.values()))
    raise RuntimeError("No workspaces configured. Run 'pensieve init <path>' first.")


def _all_engines():
    _init()
    return list(_engines.items())


@mcp.tool()
def search_code(query: str, max_tokens: int = 4000, workspace: str = "") -> str:
    """Search the indexed codebase using keywords or natural language.

    Returns the most relevant code chunks ranked by BM25 text relevance,
    symbol name matching, and code-graph proximity, packed within a token budget.

    Args:
        query: Search query (keywords or natural language description).
        max_tokens: Maximum tokens to return (default 4000).
        workspace: Optional workspace path to search in. Searches all if empty.
    """
    ws = workspace if workspace else None
    if ws:
        engine = _get_engine(ws)
        results = engine.search(query, max_tokens=max_tokens)
    else:
        results = []
        remaining = max_tokens
        for _key, eng in _all_engines():
            if remaining <= 0:
                break
            r = eng.search(query, max_tokens=remaining)
            results.extend(r)
            remaining -= sum(c.chunk.token_count for c in r)

    if not results:
        return "No results found for: " + query

    parts = [r.display for r in results]
    return "\n\n---\n\n".join(parts)


@mcp.tool()
def find_symbol(name: str, workspace: str = "") -> str:
    """Find a function, class, or variable by name across the indexed codebase.

    Returns the definition and any chunks containing the symbol.

    Args:
        name: Symbol name to search for (partial match supported).
        workspace: Optional workspace path to search in.
    """
    ws = workspace if workspace else None
    engine = _get_engine(ws)
    results = engine.find_symbol(name)
    if not results:
        return "Symbol '" + name + "' not found in the index."
    parts = [r.display for r in results]
    return "\n\n---\n\n".join(parts)


@mcp.tool()
def get_dependencies(symbol_name: str, max_depth: int = 2, workspace: str = "") -> str:
    """Get the dependency subgraph for a symbol: callers, callees, and imports.

    Args:
        symbol_name: Name of the function/class to explore.
        max_depth: How many levels of dependencies to traverse (default 2).
        workspace: Optional workspace path.
    """
    ws = workspace if workspace else None
    engine = _get_engine(ws)
    results = engine.get_dependencies(symbol_name, max_depth=max_depth)
    if not results:
        return "No dependencies found for '" + symbol_name + "'."
    parts = [r.display for r in results]
    return "\n\n---\n\n".join(parts)


@mcp.tool()
def get_file_summary(file_path: str, workspace: str = "") -> str:
    """Get a structural summary of a file: symbols, exports, imports, without full content.

    Args:
        file_path: Path to the file (relative or absolute, partial match supported).
        workspace: Optional workspace path.
    """
    ws = workspace if workspace else None
    engine = _get_engine(ws)
    summary = engine.get_file_summary(file_path)
    if summary is None:
        return "File '" + file_path + "' not found in the index."
    return json.dumps(summary, indent=2)


@mcp.tool()
def index_status(workspace: str = "") -> str:
    """Show index health stats: file count, symbol count, chunk count, edge count.

    Args:
        workspace: Optional workspace path. Shows all workspaces if empty.
    """
    _init()
    ws = workspace if workspace else None
    results = {}
    for key, db in _databases.items():
        if ws and ws not in key and key not in ws:
            continue
        stats = db.stats(key)
        stats["bm25_size"] = _bm25s[key].size
        stats["graph_nodes"] = _graphs[key].node_count
        stats["graph_edges"] = _graphs[key].edge_count
        results[key] = stats

    if not results:
        return "No workspaces indexed."
    return json.dumps(results, indent=2)


@mcp.resource("pensieve://workspace/summary")
def workspace_summary() -> str:
    """High-level workspace overview: file count, tech stack, top-level structure."""
    _init()
    summaries = {}
    for key, db in _databases.items():
        stats = db.stats(key)
        files = db.list_files(key)
        languages: dict[str, int] = {}
        for f in files:
            lang = f.language or "unknown"
            languages[lang] = languages.get(lang, 0) + 1
        summaries[key] = {
            "total_files": stats["files"],
            "total_symbols": stats["symbols"],
            "total_chunks": stats["chunks"],
            "languages": languages,
        }
    return json.dumps(summaries, indent=2)


@mcp.resource("pensieve://workspace/symbols")
def workspace_symbols() -> str:
    """All symbols indexed, grouped by file."""
    _init()
    output: dict[str, dict] = {}
    for key, db in _databases.items():
        files = db.list_files(key)
        ws_data: dict[str, list] = {}
        for f in files:
            if f.id is None:
                continue
            symbols = db.get_symbols_by_file(f.id)
            if symbols:
                ws_data[f.path] = [
                    {"name": s.name, "kind": s.kind,
                     "lines": "{}-{}".format(s.start_line, s.end_line)}
                    for s in symbols
                ]
        output[key] = ws_data
    return json.dumps(output, indent=2)


def run_server() -> None:
    """Start the MCP server with stdio transport."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
    )
    mcp.run(transport="stdio")
