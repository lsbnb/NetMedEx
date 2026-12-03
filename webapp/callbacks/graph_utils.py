from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Literal

import networkx as nx

from netmedex.edge_evidence import annotate_evidence_ranks, remove_weak_evidence_edges
from netmedex.graph import PubTatorGraphBuilder, load_graph
from netmedex.layout import LAYOUT_MAX_NODES, force_directed_layout
from netmedex.question_focus import apply_question_focus, find_question_anchors

_GRAPH_CACHE: OrderedDict[tuple, nx.Graph] = OrderedDict()
_GRAPH_CACHE_LOCK = threading.Lock()
_GRAPH_CACHE_SIZE = 2


_LAYOUT_CACHE: OrderedDict[tuple, dict | None] = OrderedDict()
_LAYOUT_CACHE_SIZE = 4
# Above this many entity nodes the one-off reference layout would take too long;
# such graphs are laid out after filtering instead (still seeded/deterministic).
REFERENCE_LAYOUT_MAX_NODES = LAYOUT_MAX_NODES


def _file_key(graph_path: str) -> tuple:
    real = os.path.realpath(graph_path)
    st = os.stat(real)
    return (real, st.st_mtime_ns, st.st_size)


def load_graph_cached(graph_path: str) -> nx.Graph:
    """Read-only shared copy of a session graph, keyed by path + mtime + size.

    Large prebuilt knowledge graphs (e.g. a 36k-article graph is ~200 MB and
    takes ~9 s to unpickle) are otherwise re-read on every slider change and
    every node expansion. Callers that mutate must work on ``.copy()``.
    """
    key = _file_key(graph_path)
    real = key[0]
    with _GRAPH_CACHE_LOCK:
        if key in _GRAPH_CACHE:
            _GRAPH_CACHE.move_to_end(key)
            return _GRAPH_CACHE[key]
    graph = load_graph(real)
    with _GRAPH_CACHE_LOCK:
        _GRAPH_CACHE[key] = graph
        while len(_GRAPH_CACHE) > _GRAPH_CACHE_SIZE:
            _GRAPH_CACHE.popitem(last=False)
    return graph


def _is_community_node(node) -> bool:
    return str(node).startswith("c") and str(node)[1:].isdigit()


def reference_layout(graph_path: str) -> dict | None:
    """Seeded layout of the whole session graph, computed once per graph file.

    Filtered views (degree, edge weight, evidence strength, communities) take
    their positions from it, so changing a filter hides or shows nodes without
    reshuffling the rest of the network. Returns None for graphs too large to
    lay out up front.
    """
    key = _file_key(graph_path)
    with _GRAPH_CACHE_LOCK:
        if key in _LAYOUT_CACHE:
            _LAYOUT_CACHE.move_to_end(key)
            return _LAYOUT_CACHE[key]
    base = load_graph_cached(graph_path)
    entity = nx.Graph()
    entity.add_nodes_from(n for n in base.nodes if not _is_community_node(n))
    entity.add_edges_from(
        (u, v)
        for u, v, d in base.edges(data=True)
        if d.get("type") != "community" and u in entity and v in entity and u != v
    )
    entity.remove_nodes_from(list(nx.isolates(entity)))
    if 0 < entity.number_of_nodes() <= REFERENCE_LAYOUT_MAX_NODES:
        pos = force_directed_layout(entity)
    else:
        pos = None
    with _GRAPH_CACHE_LOCK:
        _LAYOUT_CACHE[key] = pos
        while len(_LAYOUT_CACHE) > _LAYOUT_CACHE_SIZE:
            _LAYOUT_CACHE.popitem(last=False)
    return pos


_ANCHOR_CACHE: OrderedDict[tuple, set] = OrderedDict()


def question_anchors(graph_path: str) -> set:
    """Entities named in the graph's question (cached per graph file)."""
    key = _file_key(graph_path)
    with _GRAPH_CACHE_LOCK:
        if key in _ANCHOR_CACHE:
            return _ANCHOR_CACHE[key]
    anchors = find_question_anchors(load_graph_cached(graph_path))
    with _GRAPH_CACHE_LOCK:
        _ANCHOR_CACHE[key] = anchors
        while len(_ANCHOR_CACHE) > _LAYOUT_CACHE_SIZE:
            _ANCHOR_CACHE.popitem(last=False)
    return anchors


def _safe_question_anchors(graph_path: str | None) -> set:
    if not graph_path:
        return set()
    try:
        return question_anchors(graph_path)
    except OSError:
        return set()


def _safe_reference_layout(graph_path: str | None) -> dict | None:
    if not graph_path:
        return None
    try:
        return reference_layout(graph_path)
    except OSError:
        return None


def get_anchor_nodes(graph: nx.Graph) -> set:
    """Nodes exempt from the interactive-rendering safety caps.

    A graph may declare them explicitly in ``graph.graph["anchor_nodes"]`` (a
    merged multi-query knowledge graph has no single build query to match);
    otherwise they are matched against the build query as before.
    """
    declared = graph.graph.get("anchor_nodes")
    if declared:
        return {n for n in declared if n in graph}
    # The question entities of the Question focus view count too: a question in
    # Chinese names no English node, but the PubTator query built from it does.
    return PubTatorGraphBuilder.find_query_anchor_nodes(
        graph, graph.graph.get("query")
    ) | find_question_anchors(graph)


def filter_node(G: nx.Graph, node_degree_threshold: int, protected_nodes: set | None = None):
    """Keep nodes with at least `node_degree_threshold` links in G.

    Repeated until stable: a single pass left nodes that dropped below the
    threshold when their neighbours were removed, so "degree >= 3" still
    showed degree-1 nodes."""
    protected_nodes = protected_nodes or set()
    if not node_degree_threshold or node_degree_threshold <= 1:
        return
    while True:
        drop = [
            n for n, degree in G.degree()
            if degree < node_degree_threshold and n not in protected_nodes
        ]
        if not drop:
            return
        G.remove_nodes_from(drop)


def rebuild_graph(
    node_degree: int,
    cut_weight: int | float | list[int | float],
    format: Literal["xgmml", "html"],
    graph_path: str,
    G: nx.Graph | None = None,
    with_layout: bool = False,
    community: bool = False,
    weighting_method: Literal["freq", "npmi"] = "freq",
    confidence_threshold: float = 0.0,
    view: Literal["full", "focus"] = "full",
    keep_nodes: set | None = None,
):
    """Filtered graph for display or export.

    ``view="focus"`` returns the question subnetwork of the filtered graph
    (netmedex/question_focus.py) with radial positions; ``keep_nodes`` are node
    ids the user added (Expand / Connect) and keeps if they pass the filters.
    Falls back to the full view, with ``graph.graph["focus_unavailable"]``, when
    no entity of the question is in the graph.
    """
    # Scale cutoff if using NPMI (UI uses 0-1, backend uses 0-20)
    if weighting_method == "npmi":
        if isinstance(cut_weight, list):
            cut_weight = [w * 20 for w in cut_weight]
        elif isinstance(cut_weight, (int, float)):
            cut_weight = cut_weight * 20

    # Shallow copy: rebuild only reassigns attribute keys and removes
    # nodes/edges, so the cached original stays intact.
    graph = load_graph_cached(graph_path).copy() if G is None else G

    # Normalize all node names to lowercase for consistency across builds and pk versions
    for _, data in graph.nodes(data=True):
        if "name" in data and isinstance(data["name"], str):
            data["name"] = data["name"].lower()

    # Recalculate edge weights and widths based on current method
    PubTatorGraphBuilder.recalculate_edge_weights(graph, weighting_method)

    # Evidence-strength scores and ranks are annotated on the full graph. The
    # web view's slider hides the weakest share of the semantic edges on screen
    # in the browser and passes confidence_threshold=0; other callers may still
    # remove the globally weakest edges here.
    annotate_evidence_ranks(graph)
    if confidence_threshold and confidence_threshold > 0.0:
        remove_weak_evidence_edges(graph, confidence_threshold)

    # Anchor Protection: exempt nodes/edges matching the original build query
    # (e.g. a category term like "microRNA" expands to every miR-* node) from
    # the automatic safety caps below, so a low-frequency query-relevant
    # entity (e.g. miR-124 with edge weight 1) isn't silently dropped just
    # because it's globally low-ranked. Does NOT affect the user-adjustable
    # weight cutoff / node-degree filters further down.
    anchor_nodes = get_anchor_nodes(graph)

    # A large knowledge graph can open on its core entities only
    # (graph.graph["initial_view"] == "anchors"): users then grow the view by
    # connecting entities to them or expanding neighbors. Anchors are kept even
    # when no edge links them to another anchor.
    if graph.graph.get("initial_view") == "anchors" and anchor_nodes:
        graph = graph.subgraph(anchor_nodes).copy()
        graph.graph["num_communities"] = 0
        for node in graph.nodes:
            graph.nodes[node]["parent"] = None
        if with_layout:
            PubTatorGraphBuilder._set_network_layout(
                graph, reference_pos=_safe_reference_layout(graph_path)
            )
        PubTatorGraphBuilder.normalize_graph_ids(graph)
        return graph

    # NEW: Safety-cap for interactive rendering to prevent browser crashes
    # 1. Edge Pruning
    initial_edge_count = graph.number_of_edges()
    MAX_INTERACTIVE_EDGES = 3000
    effective_max_edges = graph.graph.get("max_edges", 0)

    # Use the smaller of user-defined max_edges or our safety cap
    if effective_max_edges <= 0 or effective_max_edges > MAX_INTERACTIVE_EDGES:
        effective_max_edges = MAX_INTERACTIVE_EDGES

    if initial_edge_count > effective_max_edges:
        print(
            f"DEBUG: Pruning large graph: {initial_edge_count} edges -> {effective_max_edges} edges limit"
        )
        PubTatorGraphBuilder._remove_edges_by_rank(
            graph, effective_max_edges, protected_nodes=anchor_nodes
        )
        graph.graph["is_pruned"] = True

    # 2. Apply cuts and rank filters (standard behavior)
    PubTatorGraphBuilder._remove_edges_by_weight(graph, edge_weight_cutoff=cut_weight)
    PubTatorGraphBuilder._remove_isolated_nodes(graph)
    # The question focus view counts links on screen (applied after the focus
    # below): filtering the whole network first kept view nodes with one link
    # at "degree >= 16" and changed which neighbours were chosen.
    if view != "focus":
        filter_node(graph, node_degree, protected_nodes=anchor_nodes)

    # 3. Node Pruning (if still too big after edge filter)
    MAX_INTERACTIVE_NODES = 1500
    if graph.number_of_nodes() > MAX_INTERACTIVE_NODES:
        # Keep nodes with highest degrees, giving anchor-protected nodes first
        # claim on the node budget (ranked among themselves by degree too).
        nodes_by_degree = sorted(graph.degree(), key=lambda x: x[1], reverse=True)
        protected_present = [n for n, _ in nodes_by_degree if n in anchor_nodes]
        other_nodes = [n for n, _ in nodes_by_degree if n not in anchor_nodes]
        to_keep = set(protected_present[:MAX_INTERACTIVE_NODES])
        remaining_budget = MAX_INTERACTIVE_NODES - len(to_keep)
        if remaining_budget > 0:
            to_keep.update(other_nodes[:remaining_budget])
        to_remove = [n for n in graph.nodes if n not in to_keep]
        graph.remove_nodes_from(to_remove)

        # Cleanup any resulting isolated edges (shouldn't be any but let's be safe)
        PubTatorGraphBuilder._remove_isolated_nodes(graph)
        graph.graph["is_pruned"] = True

    if community and format == "html":
        PubTatorGraphBuilder._set_network_communities(graph)
    else:
        # Explicitly clear community data to avoid persistent state issues
        graph.graph["num_communities"] = 0

        # Remove community nodes and their associated edges
        to_remove_nodes = [
            n for n in graph.nodes if str(n).startswith("c") and str(n)[1:].isdigit()
        ]
        graph.remove_nodes_from(to_remove_nodes)

        # Also remove any edges that might be leftover as 'community' type
        to_remove_edges = [
            (u, v) for u, v, d in graph.edges(data=True) if d.get("type") == "community"
        ]
        graph.remove_edges_from(to_remove_edges)

        # Reset parent for remaining nodes
        for node in graph.nodes:
            graph.nodes[node]["parent"] = None

    # FINAL CLEANUP: Remove isolated nodes potentially created by community detection
    # and compute layout on the final set of visible nodes.
    PubTatorGraphBuilder._remove_isolated_nodes(graph)
    focused = False
    if view == "focus":
        anchors = _safe_question_anchors(graph_path)
        sub = apply_question_focus(graph, anchors, keep_nodes) if anchors else None
        if sub is not None:
            graph, focused = sub, True  # positions: radial layout around the anchors
            # Question entities and nodes the user added always stay.
            filter_node(graph, node_degree, protected_nodes=set(anchors) | set(keep_nodes or ()))
        else:
            graph.graph["focus_unavailable"] = True
            filter_node(graph, node_degree, protected_nodes=anchor_nodes)
    if with_layout and not focused:
        PubTatorGraphBuilder._set_network_layout(
            graph, reference_pos=_safe_reference_layout(graph_path)
        )

    # Enforce stable IDs based on the FINAL state of the graph
    PubTatorGraphBuilder.normalize_graph_ids(graph)

    return graph
