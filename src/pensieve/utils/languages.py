"""Language detection and tree-sitter grammar loading."""

from __future__ import annotations

import importlib
from functools import lru_cache
from pathlib import Path

from tree_sitter import Language, Parser

_GRAMMAR_MAP: dict[str, tuple[str, str]] = {
    "python": ("tree_sitter_python", "python"),
    "typescript": ("tree_sitter_typescript", "typescript"),
    "tsx": ("tree_sitter_typescript", "tsx"),
    "javascript": ("tree_sitter_javascript", "javascript"),
    "css": ("tree_sitter_css", "css"),
}

TREESITTER_LANGUAGES = set(_GRAMMAR_MAP.keys())


@lru_cache(maxsize=16)
def get_language(lang: str) -> Language | None:
    entry = _GRAMMAR_MAP.get(lang)
    if entry is None:
        return None
    module_name, attr_name = entry
    try:
        mod = importlib.import_module(module_name)
        lang_fn = getattr(mod, "language_" + attr_name, None) or getattr(mod, "language", None)
        if lang_fn is None:
            return None
        return Language(lang_fn())
    except Exception:
        return None


def get_parser(lang: str) -> Parser | None:
    language = get_language(lang)
    if language is None:
        return None
    return Parser(language)


def has_treesitter_support(lang: str) -> bool:
    return lang in _GRAMMAR_MAP


EXTENSION_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".css": "css",
    ".scss": "css",
}


def detect_language_for_treesitter(path: Path) -> str | None:
    return EXTENSION_TO_LANG.get(path.suffix)
