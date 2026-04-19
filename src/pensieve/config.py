"""Configuration management for Pensieve workspaces."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from .policy import RetrievalPolicy

PENSIEVE_DIR = ".pensieve"
CONFIG_FILE = "config.json"
DB_FILE = "index.db"
MEMORY_DB_FILE = "memory.db"

DEFAULT_IGNORE_DIRS = {
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".next", ".nuxt",
    "dist", "build", "out", ".output",
    ".venv", "venv", "env",
    ".pensieve", ".cursor", ".idea", ".vscode",
    "coverage", ".nyc_output",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
}

DEFAULT_IGNORE_EXTENSIONS = {
    ".pyc", ".pyo", ".so", ".dylib", ".dll", ".o", ".a",
    ".whl", ".egg",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp",
    ".woff", ".woff2", ".ttf", ".eot",
    ".pdf", ".zip", ".tar", ".gz", ".bz2",
    ".lock", ".map",
}

SUPPORTED_EXTENSIONS = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".css": "css",
    ".scss": "scss",
    ".jinja": "jinja2",
    ".jinja2": "jinja2",
    ".html": "html",
    ".json": "json",
    ".md": "markdown",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".sh": "bash",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
}


@dataclass
class WorkspaceConfig:
    path: str
    ignore_dirs: set[str] = field(default_factory=lambda: set(DEFAULT_IGNORE_DIRS))
    ignore_extensions: set[str] = field(default_factory=lambda: set(DEFAULT_IGNORE_EXTENSIONS))

    @property
    def root(self) -> Path:
        return Path(self.path).resolve()

    @property
    def pensieve_dir(self) -> Path:
        return self.root / PENSIEVE_DIR

    @property
    def db_path(self) -> Path:
        return self.pensieve_dir / DB_FILE

    @property
    def memory_db_path(self) -> Path:
        return self.pensieve_dir / MEMORY_DB_FILE

    def ensure_dirs(self) -> None:
        self.pensieve_dir.mkdir(parents=True, exist_ok=True)


@dataclass
class PensieveConfig:
    workspaces: list[WorkspaceConfig] = field(default_factory=list)
    token_budget: int = 4000
    max_chunk_lines: int = 80
    retrieval_policy: RetrievalPolicy = field(default_factory=RetrievalPolicy)

    def save(self, path: Path) -> None:
        data = {
            "workspaces": [{"path": w.path} for w in self.workspaces],
            "token_budget": self.retrieval_policy.default_max_tokens,
            "max_chunk_lines": self.max_chunk_lines,
            "retrieval_policy": self.retrieval_policy.to_dict(),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2))

    @classmethod
    def load(cls, path: Path) -> PensieveConfig:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        workspaces = [WorkspaceConfig(path=w["path"]) for w in data.get("workspaces", [])]
        rp = RetrievalPolicy.from_dict(data.get("retrieval_policy"))
        tb = data.get("token_budget", 4000)
        if not data.get("retrieval_policy"):
            rp = replace(rp, default_max_tokens=int(tb))
        else:
            tb = rp.default_max_tokens
        return cls(
            workspaces=workspaces,
            token_budget=int(tb),
            max_chunk_lines=data.get("max_chunk_lines", 80),
            retrieval_policy=rp,
        )

    @classmethod
    def from_env(cls) -> PensieveConfig:
        raw = os.environ.get("PENSIEVE_WORKSPACES", "")
        paths = [p.strip() for p in raw.split(",") if p.strip()]
        workspaces = [WorkspaceConfig(path=p) for p in paths]
        rp = RetrievalPolicy.from_dict(_env_retrieval_policy_dict())
        tb = os.environ.get("PENSIEVE_TOKEN_BUDGET")
        if tb is not None:
            rp = replace(rp, default_max_tokens=int(tb))
        return cls(
            workspaces=workspaces,
            token_budget=rp.default_max_tokens,
            max_chunk_lines=int(os.environ.get("PENSIEVE_MAX_CHUNK_LINES", "80")),
            retrieval_policy=rp,
        )


def _env_retrieval_policy_dict() -> dict | None:
    raw = os.environ.get("PENSIEVE_RETRIEVAL_POLICY_JSON", "")
    if not raw.strip():
        return None
    import json
    return json.loads(raw)


def get_global_config_path() -> Path:
    return Path.home() / ".config" / "pensieve" / CONFIG_FILE


def load_global_config() -> PensieveConfig:
    return PensieveConfig.load(get_global_config_path())


def should_ignore_path(path: Path, workspace: WorkspaceConfig) -> bool:
    parts = path.relative_to(workspace.root).parts
    for part in parts:
        if part in workspace.ignore_dirs:
            return True
    if path.suffix in workspace.ignore_extensions:
        return True
    return False


def detect_language(path: Path) -> str | None:
    return SUPPORTED_EXTENSIONS.get(path.suffix)
