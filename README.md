# Pensieve

Local code intelligence server that pre-indexes your codebases using BM25 text search, tree-sitter AST parsing, and dependency graphs. Exposes the index as an MCP server so Cursor (or any MCP-compatible client) queries only the relevant context instead of sending the entire workspace on every request.

## Quick Start

```bash
# Install (from repo root)
cd pensieve
uv sync

# Register a project and build the index (one-time per repo)
uv run pensieve init /path/to/your/codebase

# Optional: keep the index fresh while you edit
uv run pensieve watch

# MCP server (used by Cursor; usually started by the IDE, not manually)
uv run pensieve serve
```

### Typical workflow for you

1. **In the repo you care about**, run `uv run pensieve init .` (or pass an absolute path). This adds the workspace to `~/.config/pensieve/config.json` and writes the SQLite index under `<repo>/.pensieve/index.db`.
2. **Point Cursor at Pensieve** via MCP (see below). Set `PENSIEVE_WORKSPACES` to that repo path if you do not rely on the global config alone.
3. **Ask questions in chat** as usual. The model should use Pensieve tools (`search_code`, `find_symbol`, etc.) to pull **ranked, budgeted** chunks instead of scanning whole trees.
4. **After large git operations** (e.g. revert/checkout) without `watch` running, run `uv run pensieve index --git-aware` or a normal `uv run pensieve index` to refresh.

Terminal checks without Cursor:

```bash
uv run pensieve status
uv run pensieve query "your keywords" --max-tokens 2000
# Limit to one registered workspace when you have several:
uv run pensieve query "auth flow" -w /path/to/repo --max-tokens 1500
```

## CLI Commands

| Command | Description |
|---------|-------------|
| `pensieve init <path>` | Add workspace to global config and run a full index |
| `pensieve index` | Re-index all configured workspaces |
| `pensieve index --git-aware` | Re-index only files changed since the last recorded `git` HEAD (see Git-aware indexing) |
| `pensieve index -w <path>` | Re-index workspaces whose path contains the string |
| `pensieve watch` | Watch the filesystem and incrementally re-index |
| `pensieve prune` | Drop index rows for files deleted on disk |
| `pensieve serve` | Start the MCP server (stdio; for Cursor integration) |
| `pensieve query "<text>"` | Search the index from the terminal (`-w` / `--workspace` to narrow) |
| `pensieve status` | Index stats per configured workspace |
| `pensieve memory clear` | Delete persisted workspace memory (`-w` to match one workspace) |

## Configuration

Global config: `~/.config/pensieve/config.json`.

- **`token_budget`** — default token budget for retrieval (also exposed as `retrieval_policy.default_max_tokens`).
- **`retrieval_policy`** — tunable knobs: `top_k`, `rrf_k`, graph depths, `planner_model`, `path_penalty_globs`, `metrics_log_enabled`, etc.

Environment (optional overrides):

| Variable | Purpose |
|----------|---------|
| `PENSIEVE_WORKSPACES` | Comma-separated workspace roots (MCP often sets this) |
| `PENSIEVE_TOKEN_BUDGET` | Default max tokens for search results |
| `PENSIEVE_MAX_CHUNK_LINES` | Chunk size when indexing |
| `PENSIEVE_RETRIEVAL_POLICY_JSON` | JSON object merged into `RetrievalPolicy` |
| `PENSIEVE_PLANNER_OPENAI_API_KEY` | If set, `plan_retrieval` can call OpenAI for a structured plan |
| `PENSIEVE_PLANNER_MODEL` | Model id for the planner (default `gpt-4o-mini`) |

## Cursor Integration

Add to `~/.cursor/mcp.json` (adjust paths):

```json
{
  "mcpServers": {
    "pensieve": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/pensieve", "pensieve", "serve"],
      "env": {
        "PENSIEVE_WORKSPACES": "/path/to/workspace1,/path/to/workspace2"
      }
    }
  }
}
```

If `PENSIEVE_WORKSPACES` is empty, the server loads workspaces from the global config file (after you have run `pensieve init` at least once). Restart Cursor after changing MCP config.

## MCP Tools

| Tool | Purpose |
|------|---------|
| `search_code` | BM25 + symbol + graph fusion; optional **`session_id`** + **`exclude_seen`** to avoid resending the same chunks in one MCP process (saves tokens). First line of the reply is JSON metadata (`intent`, counts, token estimates). Use **`max_tokens=0`** to apply the policy default. |
| `plan_retrieval` | Returns a small JSON plan (sub-queries, token ceiling). Heuristic by default; optional OpenAI when `PENSIEVE_PLANNER_OPENAI_API_KEY` is set. |
| `find_symbol` | Look up a function/class/variable by name |
| `get_dependencies` | Dependency neighborhood for a symbol |
| `get_file_summary` | Structural summary of a file (symbols, no full file body) |
| `index_status` | Stats; includes `index_epoch` and `last_git_head` when present |
| `memory_get` / `memory_set` / `memory_list` | Durable **local** workspace memory in `<repo>/.pensieve/memory.db` |
| `retrieval_feedback` | Register comma-separated path **globs** to down-rank noisy paths in future searches |

### Session and memory (cost-focused)

- Reuse the same **`session_id`** string across `search_code` calls in a thread so previously returned chunks can be skipped when **`exclude_seen`** is true.
- Use **`memory_set`** for stable facts (conventions, API bases) and **`retrieval_feedback`** when certain paths are consistently unhelpful.

## Git-aware indexing

Pensieve stores **`last_git_head`** in the index metadata. After you run `pensieve index --git-aware`, only files that differ between the previous recorded commit and the current `HEAD` are re-indexed (plus prune). First run with no stored head performs a full index and records `HEAD`.

Use this when batch git operations might bypass the file watcher (e.g. `git revert` / `checkout` without `watch` running).

## Measuring Token Savings

Pensieve is most useful when the model needs to understand a large codebase without
reading many full files. A simple way to validate that is to run an A/B test:
one Cursor session with Pensieve enabled and another without it, both using the
same prompt on a fresh chat.

### Test Goal

Measure whether Pensieve reduces token-heavy exploration by replacing repeated
workspace scans and full-file reads with targeted MCP queries.

### Suggested Setup

Use two separate Cursor accounts or two truly cold sessions:

| Detail | Control | Pensieve |
|--------|---------|----------|
| Model | Sonnet 4.6 | Sonnet 4.6 |
| Workspace | Same multi-root workspace | Same multi-root workspace |
| Pensieve MCP | Disabled | Enabled |
| Chat state | Fresh chat | Fresh chat |

Using separate accounts is ideal because it avoids shared chat history and
internal caching between rounds.

### Recommended Test Prompt

Use the exact same prompt in both sessions:

```text
In the report generation trigger flow, add pastValue support.
When a report is generated, each investigation result should include
a pastValue field that contains the patient's previous result for
the same test (if available). Trace the full flow from the trigger
endpoint through the worker, renderer, and finally into the report
template/component output. Show me what needs to change at each layer.
```

This is a good benchmark because it forces the model to trace behavior across
multiple layers and files instead of answering from a single local code snippet.

### Pre-Test Checklist

For the Pensieve session:

```bash
uv run pensieve status
```

Before starting, confirm:

- the index is fresh for the target workspaces
- Pensieve is configured in `~/.cursor/mcp.json`
- Cursor has been restarted after config changes
- a new chat can successfully access Pensieve tools

For both sessions, keep the workspace identical and begin from a fresh chat.

### Execution

1. Open the same workspace in both sessions.
2. Start a new chat in each session.
3. Select the same model in both sessions.
4. In the Pensieve session, give a short tool preference hint first:

```text
Use the pensieve MCP tools (search_code, find_symbol, get_dependencies,
get_file_summary, plan_retrieval when the task is broad) to understand the codebase
before making changes. Prefer searching over reading entire files. Reuse a stable
session_id on search_code when iterating so duplicate chunks are skipped.
```

5. Send the benchmark prompt in both sessions.
6. Do not interact while the model is working.
7. Record wall time, tool usage, and answer quality.

### What to Compare

Track these metrics for each run:

- premium requests consumed
- response wall time
- full file reads
- partial file reads
- search calls
- Pensieve tool calls
- total tool calls
- answer quality
- whether the correct files and layers were identified

Suggested quality rubric:

- trigger endpoint identified
- worker/task layer traced correctly
- renderer payload/schema identified
- template or component changes identified
- both codebases covered when relevant
- final implementation direction is workable

### Expected Outcome

Without Pensieve, the model will usually rely on repeated search-plus-read loops
across large files. With Pensieve, it should be able to start with `search_code`,
use `find_symbol` and `get_dependencies` to narrow the flow, and only read a
small number of files in full when necessary.

In practice, the Pensieve path should lead to:

- fewer full-file reads
- fewer total tool calls
- less token-heavy workspace exploration
- similar or better answer quality

### If Pensieve Is Ignored

If the model still reads files directly instead of using Pensieve first, add a
Cursor rule like this:

```text
---
description: Use Pensieve for codebase exploration
globs: **/*
---

When exploring the codebase or understanding code structure, prefer using the
pensieve MCP tools (search_code, find_symbol, get_dependencies, get_file_summary)
over reading entire files. Only read full files when you need to make edits.
```

### Useful CLI Commands

```bash
# Check index health
uv run pensieve status

# Re-index after code changes
uv run pensieve index

# Re-index only what git changed since last recorded HEAD
uv run pensieve index --git-aware

# Preview search results for a complex query
uv run pensieve query "report generation trigger pastValue investigation" --max-tokens 2000

# Watch for live changes
uv run pensieve watch
```

## How It Works

1. **Tree-sitter** parses source files into ASTs, extracting functions, classes, imports, and exports as discrete symbols.
2. Symbols are chunked at semantic boundaries (not arbitrary line windows) and stored in **SQLite** under `<workspace>/.pensieve/index.db`.
3. A **BM25** index is built over the chunks for fast keyword retrieval.
4. A **code graph** (NetworkX) tracks relationships — who calls whom, who imports what.
5. The **query engine** classifies a **heuristic intent**, fuses BM25 scores, symbol-name matches, and graph proximity via reciprocal rank fusion (configurable `rrf_k`), applies optional **path penalties**, then packs results within a token budget. **Retrieval metrics** can be logged locally for analysis.
6. The **MCP server** reloads BM25/graph when the index database file changes on disk (e.g. another terminal ran `index` or `watch`), so long-lived `serve` processes stay fresh.
7. Optional **workspace memory** and **session-scoped chunk tracking** reduce repeated context in agent loops.
