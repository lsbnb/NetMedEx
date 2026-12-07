"""Initial network layout: deterministic, untangled, and stable across filters."""

import networkx as nx
import numpy as np

from netmedex.graph import PubTatorGraphBuilder
from netmedex.layout import force_directed_layout, positions_from_reference


def _crossings(graph, pos):
    edges = [(u, v) for u, v in graph.edges if u != v]

    def orient(p, q, r):
        return np.sign((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]))

    count = 0
    for i, (a, b) in enumerate(edges):
        for c, d in edges[i + 1 :]:
            if {a, b} & {c, d}:
                continue
            pa, pb, pc, pd = pos[a], pos[b], pos[c], pos[d]
            if orient(pa, pb, pc) * orient(pa, pb, pd) < 0 and orient(pc, pd, pa) * orient(pc, pd, pb) < 0:
                count += 1
    return count


def _clustered_graph():
    # Four dense clusters joined by a few bridges: a tangled layout crosses the
    # bridges through other clusters, a good one keeps the clusters apart.
    g = nx.Graph()
    for c in range(4):
        sub = nx.gnm_random_graph(15, 35, seed=c)
        g.add_edges_from((f"{c}-{u}", f"{c}-{v}") for u, v in sub.edges)
    g.add_edges_from([("0-0", "1-0"), ("1-1", "2-1"), ("2-2", "3-2"), ("3-3", "0-3")])
    return g


def test_layout_is_deterministic():
    g = _clustered_graph()
    a, b = force_directed_layout(g), force_directed_layout(g)
    assert all(np.allclose(a[n], b[n]) for n in g)


def test_layout_crosses_less_than_previous_spring_settings():
    g = _clustered_graph()
    old = [
        _crossings(g, nx.spring_layout(g, scale=800, k=0.8, iterations=50, seed=s)) for s in range(3)
    ]
    new = _crossings(g, force_directed_layout(g))
    assert new < min(old)


def test_filtered_view_reuses_reference_positions():
    g = _clustered_graph()
    ref = force_directed_layout(g)
    sub = g.subgraph([n for n in g if not n.startswith("3-")]).copy()
    PubTatorGraphBuilder._set_network_layout(sub, reference_pos=ref)
    assert all(np.allclose(sub.nodes[n]["pos"], ref[n]) for n in sub)


def test_node_missing_from_reference_is_placed_near_its_neighbours():
    g = nx.path_graph(["a", "b", "c"])
    ref = {"a": np.array([0.0, 0.0]), "b": np.array([100.0, 0.0])}
    pos = positions_from_reference(g, ref)
    assert np.linalg.norm(pos["c"] - ref["b"]) < 50
    assert "z" not in positions_from_reference(nx.Graph([("z", "y")]), ref)


def test_rebuild_keeps_positions_when_filters_change(tmp_path):
    from webapp.callbacks import graph_utils

    g = _clustered_graph()
    nx.set_edge_attributes(g, 1, "edge_weight")
    path = tmp_path / "g.pkl"
    import pickle

    path.write_bytes(pickle.dumps(g))
    graph_utils._LAYOUT_CACHE.clear()
    ref = graph_utils.reference_layout(str(path))
    assert ref is not None and set(ref) == set(g)
    assert graph_utils.reference_layout(str(path)) is ref  # cached per file


def test_degree_filter_does_not_move_remaining_nodes(tmp_path):
    import pickle

    from webapp.callbacks.graph_utils import rebuild_graph

    g = _clustered_graph()
    nx.set_edge_attributes(g, 1, "edge_weight")
    nx.set_node_attributes(g, "Gene", "type")
    path = tmp_path / "g.pkl"
    path.write_bytes(pickle.dumps(g))
    full = rebuild_graph(1, [0, 20], "html", graph_path=str(path), with_layout=True)
    # Degree is applied until stable (a 4-core here: 36 of 60 nodes; >= 5 leaves none).
    hubs = rebuild_graph(4, [0, 20], "html", graph_path=str(path), with_layout=True)
    assert 0 < hubs.number_of_nodes() < full.number_of_nodes()
    assert all(np.allclose(hubs.nodes[n]["pos"], full.nodes[n]["pos"]) for n in hubs)


def test_numpy_positions_reach_the_browser():
    """Regression: networkx positions are numpy arrays; the Cytoscape exporter
    only accepted list/tuple, so every node fell back to a hash ring."""
    from netmedex.cytoscape_js import create_cytoscape_node

    node = create_cytoscape_node(("n1", {"type": "Gene", "pos": np.array([12.5, -3.25])}))
    assert node["position"] == {"x": 12.5, "y": -3.25}


def test_small_components_are_packed_next_to_the_main_network():
    g = _clustered_graph()
    g.add_edge("x", "y")  # a two-node component, as in real graphs
    pos = force_directed_layout(g)
    main = np.array([pos[n] for n in g if n not in ("x", "y")])
    span = main.max(axis=0) - main.min(axis=0)
    total = np.array(list(pos.values()))
    assert np.all(total.max(axis=0) - total.min(axis=0) <= span * 1.5)


def test_layout_runs_only_when_sent():
    """Adding/removing elements must not re-run the whole-graph layout; rebuilds
    send a fresh layout object so the shallow prop diff still applies it."""
    import ast
    from pathlib import Path

    from webapp.callbacks.graph_update import get_layout_config, run_layout

    src = Path(__file__).resolve().parents[1] / "webapp" / "components" / "graph.py"
    calls = [
        n for n in ast.walk(ast.parse(src.read_text()))
        if isinstance(n, ast.Call) and any(k.arg == "id" and getattr(k.value, "value", None) == "cy" for k in n.keywords)
    ]
    (cy,) = calls
    assert {k.arg: getattr(k.value, "value", None) for k in cy.keywords}["autoRefreshLayout"] is False
    cfg = get_layout_config("fcose", 90000, node_count=50)
    a, b = run_layout(cfg), run_layout(cfg)
    assert a["name"] == "fcose" and "_run" in a and a is not b and "_run" not in cfg


def test_single_anchor_zero_origin_position_is_preserved():
    from netmedex.cytoscape_js import create_cytoscape_node

    node = create_cytoscape_node(("anc", {"type": "Disease", "name": "ad", "pos": (0.0, 0.0)}))
    assert node["position"] == {"x": 0.0, "y": 0.0}


def test_resolve_overlaps_separates_nodes_and_keeps_pins():
    from netmedex.layout import resolve_overlaps

    g = nx.Graph()
    g.add_node("a", name="alzheimer's disease")
    g.add_node("b", name="mitochondrial dysfunction")
    g.add_node("c", name="cognitive impairment")
    initial = {
        "a": (0.0, 0.0),
        "b": (4.0, 2.0),
        "c": (8.0, -3.0),
    }
    res1 = resolve_overlaps(g, initial, min_gap=20.0, max_iter=35, pin_nodes={"a"})
    res2 = resolve_overlaps(g, initial, min_gap=20.0, max_iter=35, pin_nodes={"a"})
    assert np.allclose(res1["a"], [0.0, 0.0])
    assert math_hypot(res1["b"], res1["a"]) > 40.0
    assert math_hypot(res1["c"], res1["b"]) > 40.0
    assert all(np.allclose(res1[k], res2[k]) for k in res1)


def math_hypot(p, q):
    return float(np.hypot(p[0] - q[0], p[1] - q[1]))
