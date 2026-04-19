"""MCP server exposing Pensieve code intelligence tools via stdio transport."""

from __future__ import annotations

import json
import logging
from dataclasses import replace

from mcp.server.fastmcp import FastMCP

from .config import PensieveConfig, WorkspaceConfig, get_global_config_path
from .indexer.bm25_index import BM25Index
from .indexer.graph import CodeGraph
from .indexer.pipeline import IndexPipeline
from .memory_store import MemoryStore
from . import planner as planner_mod
from .policy import RetrievalPolicy
from .query.engine import QueryEngine
from .session import SessionStore
from .store.database import Database

logger = logging.getLogger("pensieve.server")

mcp = FastMCP(
    "Pensieve",
    instructions=(
        "Pensieve is a local code intelligence server. It pre-indexes your codebases "
        "using BM25 text search, tree-sitter AST parsing, and dependency graphs. "
        "Use its tools to search code, find symbols, explore dependencies, and get "
        "file summaries without sending the entire workspace to the LLM. "
        "Pass session_id on search_code to avoid repeating chunks already sent (cost savings). "
        "Use memory_get / memory_set for durable workspace facts. "
        "Use plan_retrieval for a structured retrieval plan before large searches."
    ),
)

_engines: dict[str, QueryEngine] = {}
_databases: dict[str, Database] = {}
_bm25s: dict[str, BM25Index] = {}
_graphs: dict[str, CodeGraph] = {}
_memories: dict[str, MemoryStore] = {}
_last_db_mtime: dict[str, float] = {}
_runtime_config: PensieveConfig | None = None
_initialized = False

_sessions = SessionStore()
_PENALTIES_KEY = "_retrieval_penalties"


def _config() -> PensieveConfig:
    global _runtime_config
    if _runtime_config is None:
        cfg = PensieveConfig.from_env()
        if not cfg.workspaces:
            cfg = PensieveConfig.load(get_global_config_path())
        _runtime_config = cfg
    return _runtime_config


def _bump_config_penalties(globs: list[str]) -> None:
    """Persist noise path globs into global config retrieval_policy."""
    cfg = _config()
    merged = list(dict.fromkeys(cfg.retrieval_policy.path_penalty_globs + globs))
    cfg.retrieval_policy = replace(cfg.retrieval_policy, path_penalty_globs=merged)
    cfg.save(get_global_config_path())


def _init() -> None:
    global _initialized
    if _initialized:
        return

    config = _config()
    for ws in config.workspaces:
        _init_workspace(ws, config.max_chunk_lines)

    _initialized = True
    logger.info("Pensieve initialized with %d workspace(s)", len(config.workspaces))


def _reload_workspace_engine(ws_key: str) -> None:
    db = _databases[ws_key]
    bm25 = _bm25s[ws_key]
    graph = _graphs[ws_key]
    chunks = db.get_all_chunks(ws_key)
    chunk_ids = [c.id for c in chunks if c.id is not None]
    texts = [c.content for c in chunks]
    bm25.build(chunk_ids, texts)
    graph.build_from_db(db)
    _engines[ws_key] = QueryEngine(db, bm25, graph)
    try:
        _last_db_mtime[ws_key] = db.db_path.stat().st_mtime
    except OSError:
        pass


def _maybe_reload(ws_key: str) -> None:
    db = _databases.get(ws_key)
    if not db:
        return
    try:
        mtime = db.db_path.stat().st_mtime
    except OSError:
        return
    if _last_db_mtime.get(ws_key) != mtime:
        logger.info("Index database changed; reloading BM25 and graph for %s", ws_key)
        _reload_workspace_engine(ws_key)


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
    _memories[key] = MemoryStore(ws.memory_db_path)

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
    try:
        _last_db_mtime[key] = db.db_path.stat().st_mtime
    except OSError:
        _last_db_mtime[key] = 0.0


def _effective_policy(ws_key: str) -> RetrievalPolicy:
    base = _config().retrieval_policy
    mem = _memories.get(ws_key)
    extra: list[str] = []
    if mem:
        e = mem.get(ws_key, _PENALTIES_KEY)
        if e:
            try:
                loaded = json.loads(e.value)
                if isinstance(loaded, list):
                    extra = [str(x) for x in loaded]
            except json.JSONDecodeError:
                pass
    if not extra:
        return base
    return replace(
        base,
        path_penalty_globs=list(dict.fromkeys(base.path_penalty_globs + extra)),
    )


def _resolve_workspace_key(workspace: str | None) -> str:
    _init()
    if workspace:
        for key in _engines:
            if workspace in key or key in workspace:
                _maybe_reload(key)
                return key
    if _engines:
        k = next(iter(_engines.keys()))
        _maybe_reload(k)
        return k
    raise RuntimeError("No workspaces configured. Run 'pensieve init <path>' first.")


def _get_engine(workspace: str | None):
    key = _resolve_workspace_key(workspace)
    return _engines[key], key


def _format_search_response(meta: dict, parts: list[str]) -> str:
    return json.dumps(meta, default=str) + "\n---\n\n" + "\n\n---\n\n".join(parts)


@mcp.tool()
def search_code(
    query: str,
    max_tokens: int = 0,
    workspace: str = "",
    session_id: str = "",
    exclude_seen: bool = True,
) -> str:
    """Search the indexed codebase using keywords or natural language.

    First line is JSON metadata (intent, token counts, session stats). Then code chunks.
    Pass session_id to skip chunks already returned in this MCP process (reduces token cost).

    Args:
        query: Search query (keywords or natural language description).
        max_tokens: Maximum tokens to return; 0 uses retrieval policy default.
        workspace: Optional workspace path to search in. Searches all if empty.
        session_id: Optional session id for incremental context (excludes previously sent chunks).
        exclude_seen: If true and session_id set, omit chunks already sent in this session.
    """
    cfg = _config()
    budget = max_tokens if max_tokens > 0 else cfg.retrieval_policy.default_max_tokens
    ws_filter = workspace if workspace else None

    if ws_filter:
        engine, ws_key = _get_engine(ws_filter)
        exclude_ids: set[int] | None = None
        if session_id and exclude_seen:
            exclude_ids = set(_sessions.get(session_id).seen_chunk_ids)
        pol = _effective_policy(ws_key)
        outcome = engine.search(
            query,
            max_tokens=budget,
            policy=pol,
            exclude_chunk_ids=exclude_ids,
            exclude_seen=bool(session_id and exclude_seen),
            workspace_key=ws_key,
        )
        results = outcome.results
        if session_id:
            ids = [c.chunk.id for c in results if c.chunk.id is not None]
            _sessions.record_chunks(session_id, ids, outcome.total_tokens, outcome.intent)
        st = _sessions.get(session_id) if session_id else None
        meta = {
            "intent": outcome.intent,
            "new_chunk_count": outcome.new_chunk_count,
            "skipped_seen_count": outcome.skipped_seen_count,
            "total_tokens": outcome.total_tokens,
            "session_tokens_estimate": st.cumulative_tokens if st else 0,
        }
        if not results:
            return json.dumps(meta) + "\n---\n\nNo results found for: " + query
        parts = [r.display for r in results]
        return _format_search_response(meta, parts)

    all_parts: list[str] = []
    metas: list[dict] = []
    remaining = budget
    collected_ids: list[int] = []
    last_intent: str | None = None
    for ws_key, engine in _engines.items():
        _maybe_reload(ws_key)
        if remaining <= 0:
            break
        exclude_ids = (
            set(_sessions.get(session_id).seen_chunk_ids)
            if session_id and exclude_seen
            else None
        )
        pol = _effective_policy(ws_key)
        outcome = engine.search(
            query,
            max_tokens=remaining,
            policy=pol,
            exclude_chunk_ids=exclude_ids,
            exclude_seen=bool(session_id and exclude_seen),
            workspace_key=ws_key,
        )
        last_intent = outcome.intent
        for r in outcome.results:
            all_parts.append(r.display)
            if r.chunk.id is not None:
                collected_ids.append(r.chunk.id)
        remaining -= outcome.total_tokens
        metas.append(
            {
                "workspace": ws_key,
                "intent": outcome.intent,
                "chunks": len(outcome.results),
                "tokens": outcome.total_tokens,
            },
        )

    if not all_parts:
        return json.dumps({"workspaces": metas}) + "\n---\n\nNo results found for: " + query

    if session_id:
        total_tok = sum(m["tokens"] for m in metas)
        _sessions.record_chunks(session_id, collected_ids, total_tok, last_intent)

    meta = {"workspaces": metas, "session_tokens_estimate": _sessions.get(session_id).cumulative_tokens if session_id else 0}
    return _format_search_response(meta, all_parts)


@mcp.tool()
def plan_retrieval(
    goal: str,
    max_tokens_ceiling: int = 4000,
    session_summary: str = "",
    workspace: str = "",
) -> str:
    """Produce a structured JSON retrieval plan (heuristic; optional OpenAI if API key set).

    Use before expensive multi-step searches to cap tokens and split sub-queries.
    """
    _init()
    cfg = _config()
    ceiling = min(max_tokens_ceiling, cfg.retrieval_policy.default_max_tokens)
    model = cfg.retrieval_policy.planner_model
    plan = planner_mod.plan_retrieval(
        goal, max_tokens_ceiling=ceiling, session_summary=session_summary, model=model,
    )
    return json.dumps(plan, indent=2)


@mcp.tool()
def memory_get(key: str, workspace: str = "") -> str:
    """Fetch a durable workspace memory value by key (local SQLite)."""
    ws_key = _resolve_workspace_key(workspace if workspace else None)
    mem = _memories[ws_key]
    e = mem.get(ws_key, key)
    if e is None:
        return json.dumps({"found": False, "key": key})
    return json.dumps(
        {
            "found": True,
            "key": e.key,
            "value": e.value,
            "confidence": e.confidence,
            "source": e.source,
            "updated_at": e.updated_at,
        },
    )


@mcp.tool()
def memory_set(
    key: str,
    value: str,
    workspace: str = "",
    scope: str = "",
    confidence: float = 1.0,
) -> str:
    """Store a fact or preference for the workspace (LLM-readable later via memory_get / memory_list)."""
    ws_key = _resolve_workspace_key(workspace if workspace else None)
    mem = _memories[ws_key]
    mid = mem.set(ws_key, key, value, scope=scope, confidence=confidence, source="user_explicit")
    return json.dumps({"ok": True, "id": mid})


@mcp.tool()
def memory_list(prefix: str = "", workspace: str = "", limit: int = 50) -> str:
    """List recent memory keys for a workspace."""
    ws_key = _resolve_workspace_key(workspace if workspace else None)
    mem = _memories[ws_key]
    entries = mem.list_keys(ws_key, prefix=prefix, limit=min(limit, 200))
    return json.dumps(
        [
            {
                "key": e.key,
                "value": e.value[:500] + ("..." if len(e.value) > 500 else ""),
                "confidence": e.confidence,
                "source": e.source,
            }
            for e in entries
        ],
        indent=2,
    )


@mcp.tool()
def retrieval_feedback(
    noise_paths: str = "",
    workspace: str = "",
) -> str:
    """Register path globs to down-rank in future searches (comma-separated). Merges into policy."""
    ws_key = _resolve_workspace_key(workspace if workspace else None)
    globs = [p.strip() for p in noise_paths.split(",") if p.strip()]
    if not globs:
        return json.dumps({"ok": False, "error": "no noise_paths provided"})
    mem = _memories[ws_key]
    existing: list[str] = []
    prev = mem.get(ws_key, _PENALTIES_KEY)
    if prev:
        try:
            existing = json.loads(prev.value)
        except json.JSONDecodeError:
            existing = []
    merged = list(dict.fromkeys(existing + globs))
    mem.set(ws_key, _PENALTIES_KEY, json.dumps(merged), scope="", confidence=1.0, source="tool_feedback")
    _bump_config_penalties(globs)
    return json.dumps({"ok": True, "penalty_globs": merged})


@mcp.tool()
def find_symbol(name: str, workspace: str = "") -> str:
    """Find a function, class, or variable by name across the indexed codebase.

    Returns the definition and any chunks containing the symbol.

    Args:
        name: Symbol name to search for (partial match supported).
        workspace: Optional workspace path to search in.
    """
    engine, ws_key = _get_engine(workspace if workspace else None)
    _maybe_reload(ws_key)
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
    engine, ws_key = _get_engine(workspace if workspace else None)
    _maybe_reload(ws_key)
    pol = _effective_policy(ws_key)
    depth = min(max_depth, pol.get_dependencies_max_depth)
    results = engine.get_dependencies(symbol_name, max_depth=depth)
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
    engine, ws_key = _get_engine(workspace if workspace else None)
    _maybe_reload(ws_key)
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
        _maybe_reload(key)
        stats = db.stats(key)
        stats["bm25_size"] = _bm25s[key].size
        stats["graph_nodes"] = _graphs[key].node_count
        stats["graph_edges"] = _graphs[key].edge_count
        stats["index_epoch"] = db.get_meta("index_epoch")
        stats["last_git_head"] = db.get_meta("last_git_head")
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
        _maybe_reload(key)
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
        _maybe_reload(key)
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
