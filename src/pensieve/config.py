"""Configuration management for Pensieve workspaces."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

PENSIEVE_DIR = ".pensieve"
CONFIG_FILE = "config.json"
DB_FILE = "index.db"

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

    def ensure_dirs(self) -> None:
        self.pensieve_dir.mkdir(parents=True, exist_ok=True)


@dataclass
class PensieveConfig:
    workspaces: list[WorkspaceConfig] = field(default_factory=list)
    token_budget: int = 4000
    max_chunk_lines: int = 80

    def save(self, path: Path) -> None:
        data = {
            "workspaces": [{"path": w.path} for w in self.workspaces],
            "token_budget": self.token_budget,
            "max_chunk_lines": self.max_chunk_lines,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2))

    @classmethod
    def load(cls, path: Path) -> PensieveConfig:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        workspaces = [WorkspaceConfig(path=w["path"]) for w in data.get("workspaces", [])]
        return cls(
            workspaces=workspaces,
            token_budget=data.get("token_budget", 4000),
            max_chunk_lines=data.get("max_chunk_lines", 80),
        )

    @classmethod
    def from_env(cls) -> PensieveConfig:
        raw = os.environ.get("PENSIEVE_WORKSPACES", "")
        paths = [p.strip() for p in raw.split(",") if p.strip()]
        workspaces = [WorkspaceConfig(path=p) for p in paths]
        return cls(
            workspaces=workspaces,
            token_budget=int(os.environ.get("PENSIEVE_TOKEN_BUDGET", "4000")),
            max_chunk_lines=int(os.environ.get("PENSIEVE_MAX_CHUNK_LINES", "80")),
        )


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
