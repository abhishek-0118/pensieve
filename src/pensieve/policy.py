"""Central retrieval policy: single source of truth for budgets, fusion, and planner flags."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RetrievalPolicy:
    """Tunable knobs for search cost and ranking. Loaded from global config."""

    default_max_tokens: int = 4000
    top_k: int = 20
    rrf_k: int = 60
    graph_expansion_depth: int = 1
    get_dependencies_max_depth: int = 2
    planner_enabled: bool = False
    planner_model: str = ""
    metrics_log_enabled: bool = True
    """Glob patterns (fnmatch) that receive a score multiplier < 1 when matching file paths."""
    path_penalty_globs: list[str] = field(default_factory=list)
    path_penalty_multiplier: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_max_tokens": self.default_max_tokens,
            "top_k": self.top_k,
            "rrf_k": self.rrf_k,
            "graph_expansion_depth": self.graph_expansion_depth,
            "get_dependencies_max_depth": self.get_dependencies_max_depth,
            "planner_enabled": self.planner_enabled,
            "planner_model": self.planner_model,
            "metrics_log_enabled": self.metrics_log_enabled,
            "path_penalty_globs": list(self.path_penalty_globs),
            "path_penalty_multiplier": self.path_penalty_multiplier,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RetrievalPolicy:
        if not data:
            return cls()
        return cls(
            default_max_tokens=int(data.get("default_max_tokens", 4000)),
            top_k=int(data.get("top_k", 20)),
            rrf_k=int(data.get("rrf_k", 60)),
            graph_expansion_depth=int(data.get("graph_expansion_depth", 1)),
            get_dependencies_max_depth=int(data.get("get_dependencies_max_depth", 2)),
            planner_enabled=bool(data.get("planner_enabled", False)),
            planner_model=str(data.get("planner_model", "")),
            metrics_log_enabled=bool(data.get("metrics_log_enabled", True)),
            path_penalty_globs=list(data.get("path_penalty_globs", [])),
            path_penalty_multiplier=float(data.get("path_penalty_multiplier", 0.5)),
        )
