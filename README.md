# Pensieve

Local code intelligence server that pre-indexes your codebases using BM25 text search, tree-sitter AST parsing, and dependency graphs. Exposes the index as an MCP server so Cursor (or any MCP-compatible client) queries only the relevant context instead of re-indexing the entire workspace every session.

## Quick Start

```bash
# Install
cd pensieve
uv sync

# Index a workspace
uv run pensieve init /path/to/your/codebase

# Start the MCP server (for Cursor)
uv run pensieve serve
```

## CLI Commands

| Command | Description |
|---------|-------------|
| `pensieve init <path>` | Initialize and index a workspace |
| `pensieve index` | Re-index all configured workspaces |
| `pensieve watch` | Watch for file changes and incrementally re-index |
| `pensieve serve` | Start the MCP server (stdio transport) |
| `pensieve query "<text>"` | Search the index from the terminal |
| `pensieve status` | Show index health and stats |

## Cursor Integration

Add to `~/.cursor/mcp.json`:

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

## MCP Tools

| Tool | Purpose |
|------|---------|
| `search_code` | Keyword/natural-language search, returns ranked chunks within a token budget |
| `find_symbol` | Lookup a function/class/variable by name — definition + usages |
| `get_dependencies` | Dependency subgraph for a symbol (callers, callees, imports) |
| `get_file_summary` | Structural summary of a file without full content |
| `index_status` | Index stats: file count, symbol count, staleness |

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
get_file_summary) to understand the codebase before making changes.
Prefer searching over reading entire files.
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

# Preview search results for a complex query
uv run pensieve query "report generation trigger pastValue investigation" --max-tokens 2000

# Watch for live changes
uv run pensieve watch
```

## How It Works

1. **Tree-sitter** parses source files into ASTs, extracting functions, classes, imports, and exports as discrete symbols.
2. Symbols are chunked at semantic boundaries (not arbitrary line windows) and stored in **SQLite**.
3. A **BM25** index is built over the chunks for fast keyword retrieval.
4. A **code graph** (networkx) tracks relationships — who calls whom, who imports what.
5. The **query engine** fuses BM25 scores, symbol-name matches, and graph proximity via reciprocal rank fusion, then packs results within a configurable token budget.
6. The **MCP server** exposes these capabilities over stdio so Cursor's LLM gets only the relevant context.
