"""Deterministic initial node positions for the interactive network.

The browser refines these with fCoSE (``randomize: False``) for graphs up to 500
nodes and shows them as-is above that, so their quality and stability decide
how tangled the network looks:

* the layout is seeded, so the same graph always gives the same picture;
* :func:`positions_from_reference` lets filtered views (degree, edge weight,
  evidence strength, communities) reuse the full graph's positions, so a filter
  change hides nodes instead of reshuffling the whole network.

Measured on a 443-node / 1050-edge graph, the previous unseeded
``spring_layout(k=1.5, iterations=50)`` start had ~127k edge crossings and the
browser result varied between ~37k and ~56k; this layout starts at ~29k, which
is also what fCoSE reaches from its own spectral initialisation.
"""

from __future__ import annotations

import zlib

import networkx as nx
import numpy as np

LAYOUT_SEED = 42
# Above this many nodes the dense O(n^2) layout is too slow to run per request.
LAYOUT_MAX_NODES = 1500


def layout_scale(graph: nx.Graph) -> int:
    has_communities = graph.graph.get("num_communities", 0) > 0
    return 1500 if (has_communities or graph.number_of_nodes() > 100) else 800


def _iteration_budget(n_nodes: int) -> int:
    # Dense Fruchterman-Reingold is O(n^2) per iteration; these budgets keep the
    # one-off cost to a few seconds at the 1500-node interactive cap, while 100
    # iterations (no measurable gain beyond) are affordable below 500 nodes.
    if n_nodes <= 500:
        return 100
    if n_nodes <= 1000:
        return 50
    return 30


def _fruchterman_reingold(graph: nx.Graph, nodes: list, seed: int, iterations: int) -> np.ndarray:
    """Seeded, unweighted Fruchterman-Reingold in the unit square (float32)."""
    n = len(nodes)
    adj = nx.to_numpy_array(graph, nodelist=nodes, weight=None, dtype=np.float32)
    np.fill_diagonal(adj, 0)
    adj = np.minimum(adj + adj.T, 1)
    pos = np.random.RandomState(seed).rand(n, 2).astype(np.float32)

    k = np.float32(np.sqrt(1.0 / n))
    t = np.float32(0.1 * max(np.ptp(pos[:, 0]), np.ptp(pos[:, 1])))
    dt = t / np.float32(iterations + 1)
    for _ in range(iterations):
        delta = pos[:, None, :] - pos[None, :, :]
        dist = np.sqrt((delta**2).sum(axis=-1))
        np.clip(dist, 0.01, None, out=dist)
        force = k * k / dist**2 - adj * dist / k
        disp = np.einsum("ijk,ij->ik", delta, force)
        length = np.sqrt((disp**2).sum(axis=-1))
        np.clip(length, 0.01, None, out=length)
        pos += disp * (t / length)[:, None]
        t -= dt
    return pos.astype(np.float64)


def _component_block(graph: nx.Graph, nodes: list, seed: int, iterations: int) -> np.ndarray:
    """Layout of one connected component, centred, with area proportional to its
    node count so that every component is drawn at the same density."""
    if len(nodes) == 1:
        return np.zeros((1, 2))
    if len(nodes) == 2:
        return np.array([[-0.5, 0.0], [0.5, 0.0]])
    pos = _fruchterman_reingold(graph, nodes, seed, iterations)
    pos -= pos.mean(axis=0)
    radius = np.abs(pos).max() or 1.0
    return pos / radius * 0.5 * np.sqrt(len(nodes))


def force_directed_layout(
    graph: nx.Graph, scale: float | None = None, seed: int = LAYOUT_SEED, iterations: int | None = None
) -> dict:
    """Seeded Fruchterman-Reingold layout (unweighted), rescaled to ``scale``.

    Unweighted on purpose: positions then do not depend on the edge-weighting
    method, so one cached layout serves every weighting/filter combination.

    Connected components are laid out separately and the smaller ones packed in
    rows under the largest: in a single force simulation they drift to the far
    corners, and fitting the viewport to them shrinks the main network.
    """
    if scale is None:
        scale = layout_scale(graph)
    if graph.number_of_nodes() == 0:
        return {}
    undirected = graph.to_undirected(as_view=True) if graph.is_directed() else graph
    components = sorted(
        (sorted(c, key=str) for c in nx.connected_components(undirected)),
        key=lambda c: (-len(c), str(c[0])),
    )
    iterations = iterations or _iteration_budget(graph.number_of_nodes())

    main = _component_block(undirected, components[0], seed, iterations)
    blocks = [(components[0], main)]
    x0, y0 = main.min(axis=0)
    x1, y1 = main.max(axis=0)
    row_width = max(x1 - x0, 4.0)
    gap = 1.0
    cursor_x, cursor_y, row_height = x0, y1 + 2 * gap, 0.0
    for comp in components[1:]:
        block = _component_block(undirected, comp, seed, iterations)
        bx0, by0 = block.min(axis=0)
        w, h = block.max(axis=0) - (bx0, by0)
        if cursor_x > x0 and cursor_x + w > x0 + row_width:
            cursor_x, cursor_y, row_height = x0, cursor_y + row_height + gap, 0.0
        blocks.append((comp, block - (bx0, by0) + (cursor_x, cursor_y)))
        cursor_x += w + gap
        row_height = max(row_height, h)

    nodes = [n for comp, _ in blocks for n in comp]
    pos = np.vstack([b for _, b in blocks])
    if len(nodes) > 1:
        pos = nx.rescale_layout(pos, scale=scale)
    return dict(zip(nodes, pos, strict=True))


def positions_from_reference(graph: nx.Graph, reference: dict) -> dict:
    """Positions for ``graph`` taken from a layout of a larger graph.

    Nodes missing from ``reference`` are placed at the centroid of their placed
    neighbours; nodes with no placed neighbour are left out (the Cytoscape
    exporter gives them a deterministic fallback position).
    """
    pos = {n: np.asarray(reference[n], dtype=float) for n in graph.nodes if n in reference}
    for node in graph.nodes:
        if node in pos:
            continue
        placed = [pos[m] for m in graph.neighbors(node) if m in pos]
        if placed:
            jitter = (zlib.crc32(str(node).encode()) % 360) * np.pi / 180.0
            pos[node] = np.mean(placed, axis=0) + 40.0 * np.array([np.cos(jitter), np.sin(jitter)])
    return pos
