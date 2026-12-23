"""Canvas positions: left to right by depth, one lane per kind of work."""

from __future__ import annotations

from luna_domain.graph import Graph

COLUMN_PX, ROW_PX = 260, 130
_LANES = {"profile": 0, "explore": 2, "segment": 3}  # everything else sits on the main lane
_MAIN_LANE = 1


def place(graph: Graph) -> Graph:
    """Fill in missing positions; existing ones are kept. Expects an acyclic graph."""
    depth = {n.id: 0 for n in graph.nodes}
    for _ in graph.nodes:
        for e in graph.edges:
            depth[e.target] = max(depth[e.target], depth[e.source] + 1)
    taken = {(n.position.get("x"), n.position.get("y")) for n in graph.nodes if n.position}
    nodes = []
    for node in graph.nodes:
        if node.position is None:
            x, y = float(depth[node.id] * COLUMN_PX), float(_LANES.get(node.kind, _MAIN_LANE) * ROW_PX)
            while (x, y) in taken:
                y += ROW_PX
            taken.add((x, y))
            node = node.model_copy(update={"position": {"x": x, "y": y}})
        nodes.append(node)
    return graph.model_copy(update={"nodes": nodes})
