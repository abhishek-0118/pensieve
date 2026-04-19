"""CLI entry point for Pensieve."""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

import click

from .config import (
    PensieveConfig,
    WorkspaceConfig,
    get_global_config_path,
    load_global_config,
)
from .memory_store import MemoryStore
from .indexer.bm25_index import BM25Index
from .indexer.graph import CodeGraph
from .indexer.pipeline import IndexPipeline
from .indexer.watcher import FileWatcher
from .query.engine import QueryEngine
from .store.database import Database


def _setup_logging(verbose=False):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, stream=sys.stderr)


def _build_pipeline(ws, max_chunk_lines=80):
    ws.ensure_dirs()
    db = Database(ws.db_path)
    bm25 = BM25Index()
    graph = CodeGraph()
    pipeline = IndexPipeline(ws, db, bm25, graph, max_chunk_lines)
    return db, bm25, graph, pipeline


@click.group()
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging.")
def main(verbose):
    """Pensieve - Local code intelligence server."""
    _setup_logging(verbose)


@main.command()
@click.argument("path", type=click.Path(exists=True, file_okay=False, resolve_path=True))
def init(path):
    """Initialize and index a workspace."""
    ws = WorkspaceConfig(path=path)
    config = load_global_config()
    existing_paths = [str(Path(w.path).resolve()) for w in config.workspaces]
    if str(ws.root) not in existing_paths:
        config.workspaces.append(ws)
        config.save(get_global_config_path())
        click.echo("Added workspace: " + str(ws.root))
    else:
        click.echo("Workspace already configured: " + str(ws.root))

    db, bm25, graph, pipeline = _build_pipeline(ws, config.max_chunk_lines)
    click.echo("Indexing " + str(ws.root) + "...")
    stats = pipeline.full_index()
    msg = "Done: {} files, {} symbols, {} chunks in {}s".format(
        stats["files"], stats["symbols"], stats["chunks"], stats["elapsed_seconds"])
    if stats.get("pruned"):
        msg += " ({} deleted files pruned)".format(stats["pruned"])
    click.echo(msg)
    if stats["errors"]:
        click.echo("Errors: " + str(stats["errors"]), err=True)
    db.close()


@main.command()
@click.option("--workspace", "-w", default=None, help="Workspace to re-index.")
@click.option(
    "--git-aware",
    is_flag=True,
    help="Only re-index files changed since last recorded git HEAD (requires git).",
)
def index(workspace, git_aware):
    """Re-index all configured workspaces (or a specific one)."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured. Run 'pensieve init' first.", err=True)
        sys.exit(1)
    for ws in config.workspaces:
        if workspace and workspace not in str(ws.root):
            continue
        click.echo("Re-indexing " + str(ws.root) + "...")
        db, bm25, graph, pipeline = _build_pipeline(ws, config.max_chunk_lines)
        if git_aware:
            stats = pipeline.sync_git()
            if not stats.get("ok"):
                click.echo("  git-aware index failed: " + str(stats.get("error", stats)), err=True)
            else:
                click.echo("  mode=" + str(stats.get("mode")) + " " + json.dumps(stats, default=str))
        else:
            stats = pipeline.full_index()
            msg = "  {} files, {} symbols, {} chunks in {}s".format(
                stats["files"], stats["symbols"], stats["chunks"], stats["elapsed_seconds"])
            if stats.get("pruned"):
                msg += " ({} deleted files pruned)".format(stats["pruned"])
            click.echo(msg)
        db.close()


@main.command()
@click.option("--workspace", "-w", default=None, help="Workspace to prune.")
def prune(workspace):
    """Remove deleted files from the index. Run after discarding changes or deleting files."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured. Run 'pensieve init' first.", err=True)
        sys.exit(1)
    for ws in config.workspaces:
        if workspace and workspace not in str(ws.root):
            continue
        db, bm25, graph, pipeline = _build_pipeline(ws, config.max_chunk_lines)
        chunks = db.get_all_chunks(str(ws.root))
        bm25.build(
            [c.id for c in chunks if c.id is not None],
            [c.content for c in chunks])
        graph.build_from_db(db)
        pruned = pipeline.prune()
        if pruned:
            click.echo("Pruned {} deleted file(s) from {}".format(pruned, ws.root))
        else:
            click.echo("No stale files in " + str(ws.root))
        db.close()


@main.command()
@click.option("--workspace", "-w", default=None, help="Workspace to watch.")
def watch(workspace):
    """Watch for file changes and incrementally re-index."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured. Run 'pensieve init' first.", err=True)
        sys.exit(1)

    watchers = []
    for ws in config.workspaces:
        if workspace and workspace not in str(ws.root):
            continue
        db, bm25, graph, pipeline = _build_pipeline(ws, config.max_chunk_lines)
        existing_stats = db.stats(str(ws.root))
        if existing_stats["files"] == 0:
            click.echo("Running full index for " + str(ws.root) + "...")
            pipeline.full_index()
        else:
            chunks = db.get_all_chunks(str(ws.root))
            bm25.build(
                [c.id for c in chunks if c.id is not None],
                [c.content for c in chunks])
            graph.build_from_db(db)

        def _make_change_handler(p):
            return lambda fp: p.index_single_file(fp)

        def _make_delete_handler(p):
            return lambda fp: p.remove_file(fp)

        fw = FileWatcher(ws, _make_change_handler(pipeline), _make_delete_handler(pipeline))
        fw.start()
        watchers.append(fw)
        click.echo("Watching " + str(ws.root))

    click.echo("Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        for fw in watchers:
            fw.stop()
        click.echo("Stopped.")


@main.command()
def serve():
    """Start the MCP server (stdio transport, for Cursor integration)."""
    from .server import run_server
    run_server()


@main.command("query")
@click.argument("query_text")
@click.option("--max-tokens", "-t", type=int, default=4000, help="Token budget.")
@click.option("--workspace", "-w", default=None, help="Specific workspace.")
def query_cmd(query_text, max_tokens, workspace):
    """Search the index from the terminal."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured. Run 'pensieve init' first.", err=True)
        sys.exit(1)

    all_results = []
    for ws in config.workspaces:
        if workspace and workspace not in str(ws.root):
            continue
        db, bm25, graph, pipeline = _build_pipeline(ws, config.max_chunk_lines)
        chunks = db.get_all_chunks(str(ws.root))
        bm25.build(
            [c.id for c in chunks if c.id is not None],
            [c.content for c in chunks])
        graph.build_from_db(db)
        engine = QueryEngine(db, bm25, graph)
        outcome = engine.search(
            query_text,
            max_tokens=max_tokens,
            policy=config.retrieval_policy,
            exclude_seen=False,
            workspace_key=str(ws.root),
        )
        all_results.extend(outcome.results)
        db.close()

    if not all_results:
        click.echo("No results for: " + query_text)
        return

    for r in all_results:
        click.echo("")
        click.echo("=" * 60)
        click.echo(r.display)

    total_tokens = sum(r.chunk.token_count for r in all_results)
    click.echo("")
    click.echo(str(len(all_results)) + " result(s), ~" + str(total_tokens) + " tokens")


@main.command()
def status():
    """Show index health and stats."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured. Run 'pensieve init' first.", err=True)
        sys.exit(1)

    for ws in config.workspaces:
        db = Database(ws.db_path)
        stats = db.stats(str(ws.root))
        click.echo("")
        click.echo(str(ws.root))
        click.echo("  Files:   " + str(stats["files"]))
        click.echo("  Symbols: " + str(stats["symbols"]))
        click.echo("  Chunks:  " + str(stats["chunks"]))
        click.echo("  Edges:   " + str(stats["edges"]))
        files = db.list_files(str(ws.root))
        if files:
            latest = max(files, key=lambda f: f.last_indexed)
            click.echo("  Last indexed: " + latest.last_indexed)
            languages = {}
            for f in files:
                lang = f.language or "other"
                languages[lang] = languages.get(lang, 0) + 1
            click.echo("  Languages: " + json.dumps(languages))
        db.close()


@main.group()
def memory():
    """Manage durable workspace memory (.pensieve/memory.db)."""


@memory.command("clear")
@click.option(
    "--workspace",
    "-w",
    default=None,
    help="Only clear memory for this workspace path (substring match).",
)
def memory_clear(workspace):
    """Remove all stored memory rows (LLM facts and retrieval penalties)."""
    config = load_global_config()
    if not config.workspaces:
        click.echo("No workspaces configured.", err=True)
        sys.exit(1)
    cleared_any = False
    for ws in config.workspaces:
        if workspace and workspace not in str(ws.root):
            continue
        cleared_any = True
        store = MemoryStore(ws.memory_db_path)
        n = store.delete_all(str(ws.root))
        store.close()
        click.echo("Cleared {} row(s) for {}".format(n, ws.root))
    if workspace and not cleared_any:
        click.echo("No workspace matched: " + workspace, err=True)
        sys.exit(1)
