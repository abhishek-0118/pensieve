"""Tree-sitter based AST parser for extracting symbols and relationships."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from tree_sitter import Node

from ..utils.languages import get_parser, has_treesitter_support


@dataclass
class ParsedSymbol:
    name: str
    kind: str
    start_line: int
    end_line: int
    signature: str
    children: list[ParsedSymbol] = field(default_factory=list)


@dataclass
class ParsedRelation:
    source_name: str
    target_name: str
    edge_type: str


@dataclass
class ParseResult:
    symbols: list[ParsedSymbol]
    relations: list[ParsedRelation]
    language: str


_PYTHON_SYMBOL_TYPES = {
    "function_definition": "function",
    "class_definition": "class",
    "import_statement": "import",
    "import_from_statement": "import",
    "decorated_definition": "decorated",
}

_TS_SYMBOL_TYPES = {
    "function_declaration": "function",
    "class_declaration": "class",
    "method_definition": "method",
    "arrow_function": "function",
    "lexical_declaration": "variable",
    "variable_declaration": "variable",
    "import_statement": "import",
    "export_statement": "export",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}

_JS_SYMBOL_TYPES = {
    "function_declaration": "function",
    "class_declaration": "class",
    "method_definition": "method",
    "arrow_function": "function",
    "lexical_declaration": "variable",
    "variable_declaration": "variable",
    "import_statement": "import",
    "export_statement": "export",
}


def _get_symbol_types(lang: str) -> dict[str, str]:
    if lang == "python":
        return _PYTHON_SYMBOL_TYPES
    if lang in ("typescript", "tsx"):
        return _TS_SYMBOL_TYPES
    if lang == "javascript":
        return _JS_SYMBOL_TYPES
    return {}


def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _extract_name_python(node: Node, source: bytes) -> str:
    if node.type in ("function_definition", "class_definition"):
        name_node = node.child_by_field_name("name")
        return _node_text(name_node, source) if name_node else ""
    if node.type == "decorated_definition":
        for child in node.children:
            if child.type in ("function_definition", "class_definition"):
                return _extract_name_python(child, source)
        return ""
    if node.type in ("import_statement", "import_from_statement"):
        return _node_text(node, source).strip()
    return ""


def _extract_name_ts_js(node: Node, source: bytes) -> str:
    if node.type in ("function_declaration", "class_declaration",
                      "interface_declaration", "type_alias_declaration",
                      "enum_declaration"):
        name_node = node.child_by_field_name("name")
        return _node_text(name_node, source) if name_node else ""
    if node.type in ("lexical_declaration", "variable_declaration"):
        for child in node.children:
            if child.type == "variable_declarator":
                name_node = child.child_by_field_name("name")
                if name_node:
                    return _node_text(name_node, source)
        return ""
    if node.type == "export_statement":
        for child in node.children:
            name = _extract_name_ts_js(child, source)
            if name:
                return name
        return _node_text(node, source)[:60].strip()
    if node.type == "import_statement":
        return _node_text(node, source).strip()
    if node.type == "method_definition":
        name_node = node.child_by_field_name("name")
        return _node_text(name_node, source) if name_node else ""
    return ""


def _extract_signature(node: Node, source: bytes, lang: str) -> str:
    text = _node_text(node, source)
    lines = text.split("\n")
    if lang == "python":
        for line in lines:
            stripped = line.strip()
            if stripped.startswith(("def ", "class ", "async def ")):
                return stripped.rstrip(":")
        return lines[0][:120] if lines else ""
    return (lines[0].strip() if lines else "")[:120]


def _extract_call_names(node: Node, source: bytes) -> list[str]:
    calls = []
    if node.type in ("call", "call_expression"):
        func_node = node.child_by_field_name("function")
        if func_node:
            calls.append(_node_text(func_node, source))
    for child in node.children:
        calls.extend(_extract_call_names(child, source))
    return calls


def _extract_import_targets_python(node: Node, source: bytes) -> list[str]:
    targets = []
    if node.type == "import_statement":
        for child in node.children:
            if child.type == "dotted_name":
                targets.append(_node_text(child, source))
    elif node.type == "import_from_statement":
        module_node = node.child_by_field_name("module_name")
        if module_node:
            targets.append(_node_text(module_node, source))
    return targets


def _extract_import_targets_ts(node: Node, source: bytes) -> list[str]:
    targets = []
    if node.type == "import_statement":
        for child in node.children:
            if child.type == "string":
                targets.append(_node_text(child, source).strip("'\""))
    return targets


def parse_file(file_path: Path, language: str) -> ParseResult | None:
    if not has_treesitter_support(language):
        return ParseResult(symbols=[], relations=[], language=language)

    parser = get_parser(language)
    if parser is None:
        return ParseResult(symbols=[], relations=[], language=language)

    source = file_path.read_bytes()
    tree = parser.parse(source)
    root = tree.root_node

    symbol_types = _get_symbol_types(language)
    symbols: list[ParsedSymbol] = []
    relations: list[ParsedRelation] = []

    def _walk(node: Node) -> None:
        kind = symbol_types.get(node.type)
        if kind:
            actual_kind = kind
            if kind == "decorated":
                for child in node.children:
                    if child.type in _PYTHON_SYMBOL_TYPES:
                        actual_kind = _PYTHON_SYMBOL_TYPES[child.type]
                        break

            if language == "python":
                name = _extract_name_python(node, source)
            else:
                name = _extract_name_ts_js(node, source)

            if not name:
                name = "<anonymous:{}>".format(node.start_point[0] + 1)

            sig = _extract_signature(node, source, language)
            sym = ParsedSymbol(
                name=name, kind=actual_kind,
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                signature=sig,
            )
            symbols.append(sym)

            call_names = _extract_call_names(node, source)
            for call in call_names:
                clean = call.split(".")[-1] if "." in call else call
                if clean and clean != name:
                    relations.append(ParsedRelation(
                        source_name=name, target_name=clean, edge_type="calls"))

            if actual_kind == "import":
                if language == "python":
                    targets = _extract_import_targets_python(node, source)
                else:
                    targets = _extract_import_targets_ts(node, source)
                for t in targets:
                    relations.append(ParsedRelation(
                        source_name=name, target_name=t, edge_type="imports"))

            for child in node.children:
                _walk(child)
        else:
            for child in node.children:
                _walk(child)

    _walk(root)
    return ParseResult(symbols=symbols, relations=relations, language=language)
