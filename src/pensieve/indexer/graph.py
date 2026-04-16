"""Code dependency graph using networkx."""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from ..store.database import Database


@dataclass
class GraphNeighbor:
    symbol_id: int
    symbol_name: str
    edge_type: str
    direction: str


class CodeGraph:
    """In-memory directed graph of symbol relationships."""

    def __init__(self) -> None:
        self._graph = nx.DiGraph()
        self._symbol_names: dict[int, str] = {}

    def build_from_db(self, db: Database) -> None:
        self._graph.clear()
        self._symbol_names.clear()

        all_files = db.list_files()
        for f in all_files:
            if f.id is None:
                continue
            symbols = db.get_symbols_by_file(f.id)
            for sym in symbols:
                if sym.id is None:
                    continue
                self._graph.add_node(sym.id, name=sym.name, kind=sym.kind, file_id=f.id)
                self._symbol_names[sym.id] = sym.name

            for sym in symbols:
                if sym.id is None:
                    continue
                for edge in db.get_edges_from(sym.id):
                    self._graph.add_edge(
                        edge.source_symbol_id, edge.target_symbol_id,
                        edge_type=edge.edge_type)

    def add_symbol(self, symbol_id: int, name: str, kind: str, file_id: int) -> None:
        self._graph.add_node(symbol_id, name=name, kind=kind, file_id=file_id)
        self._symbol_names[symbol_id] = name

    def add_edge(self, source_id: int, target_id: int, edge_type: str) -> None:
        if source_id in self._graph and target_id in self._graph:
            self._graph.add_edge(source_id, target_id, edge_type=edge_type)

    def remove_file_symbols(self, file_id: int) -> None:
        to_remove = [
            n for n, data in self._graph.nodes(data=True)
            if data.get("file_id") == file_id
        ]
        self._graph.remove_nodes_from(to_remove)
        for n in to_remove:
            self._symbol_names.pop(n, None)

    def get_neighbors(self, symbol_id: int, max_depth: int = 1) -> list[GraphNeighbor]:
        if symbol_id not in self._graph:
            return []

        neighbors: list[GraphNeighbor] = []
        visited = {symbol_id}
        frontier = [symbol_id]

        for _ in range(max_depth):
            next_frontier = []
            for node in frontier:
                for _, target, data in self._graph.out_edges(node, data=True):
                    if target not in visited:
                        visited.add(target)
                        next_frontier.append(target)
                        neighbors.append(GraphNeighbor(
                            symbol_id=target,
                            symbol_name=self._symbol_names.get(target, ""),
                            edge_type=data.get("edge_type", "unknown"),
                            direction="outgoing"))
                for source, _, data in self._graph.in_edges(node, data=True):
                    if source not in visited:
                        visited.add(source)
                        next_frontier.append(source)
                        neighbors.append(GraphNeighbor(
                            symbol_id=source,
                            symbol_name=self._symbol_names.get(source, ""),
                            edge_type=data.get("edge_type", "unknown"),
                            direction="incoming"))
            frontier = next_frontier
        return neighbors

    def get_symbol_ids_for_file(self, file_id: int) -> list[int]:
        return [
            n for n, data in self._graph.nodes(data=True)
            if data.get("file_id") == file_id
        ]

    def find_symbol_ids_by_name(self, name: str) -> list[int]:
        name_lower = name.lower()
        return [
            n for n, sname in self._symbol_names.items()
            if name_lower in sname.lower()
        ]

    @property
    def node_count(self) -> int:
        return self._graph.number_of_nodes()

    @property
    def edge_count(self) -> int:
        return self._graph.number_of_edges()
