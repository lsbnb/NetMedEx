"""Question-focused view: anchors from the question, a small subnetwork, radial layout."""

import math
import pickle

import networkx as nx

from netmedex.question_focus import (
    apply_question_focus,
    find_question_anchors,
    focus_node_set,
    is_generic_node,
    radial_layout,
)


def _node(name, n_articles=1, type_="Gene"):
    return {"name": name, "type": type_, "num_articles": n_articles, "pmids": ["1"] * n_articles}


def _graph(query="How does resveratrol affect neuroinflammation in Alzheimer's disease?"):
    g = nx.Graph()
    g.graph["query"] = query
    g.graph["build_provenance"] = {
        "user_query": query,
        "pubtator_query": '"resveratrol" AND "neuroinflammation"',
    }
    for nid, name in [
        ("res", "resveratrol"),
        ("ni", "neuroinflammation"),
        ("ad", "alzheimer's disease"),
        ("rat", "rat"),  # substring of "resveratrol": must not be an anchor
        ("inf", "inflammation"),  # substring of "neuroinflammation": must not be an anchor
        ("sirt1", "sirt1"),
        ("nrf2", "nrf2"),
        ("tau", "tau"),
        ("far", "far away"),
    ]:
        g.add_node(nid, **_node(name))
    for u, v, w in [
        ("res", "sirt1", 5),
        ("sirt1", "ni", 4),  # bridge res - sirt1 - ni
        ("res", "nrf2", 3),
        ("ni", "ad", 2),
        ("ad", "tau", 6),
        ("res", "rat", 1),
        ("ni", "inf", 1),
        ("tau", "far", 1),
    ]:
        g.add_edge(u, v, edge_weight=w, type="node", relations={"1": {"co-mention"}})
    return g


def test_anchors_match_whole_words_only():
    anchors = find_question_anchors(_graph())
    assert anchors == {"res", "ni", "ad"}


def test_category_mention_keeps_the_most_cited_nodes_deterministically():
    g = nx.Graph()
    g.graph["query"] = "microRNA in stroke"
    for i in range(15):
        g.add_node(f"m{i:02d}", **_node(f"mir-{100 + i}", n_articles=3 if i < 12 else 1))
    anchors = find_question_anchors(g)
    assert len(anchors) == 10
    assert anchors == {f"m{i:02d}" for i in range(10)}  # ties broken by id


def test_focus_set_has_anchors_bridges_and_top_neighbours():
    g = _graph()
    nodes = focus_node_set(g, {"res", "ni", "ad"}, top_k=1)
    assert {"res", "ni", "ad"} <= nodes
    assert "sirt1" in nodes  # bridge between res and ni
    assert "tau" in nodes  # ad's strongest neighbour
    assert "far" not in nodes  # two hops from any anchor, not a top neighbour


def test_radial_layout_puts_anchors_in_the_centre():
    g = _graph()
    sub = g.subgraph(focus_node_set(g, {"res", "ni", "ad"})).copy()
    pos = radial_layout(sub, {"res", "ni", "ad"})
    r = {n: math.hypot(*p) for n, p in pos.items()}
    assert max(r[a] for a in ("res", "ni", "ad")) < min(r[n] for n in sub if n not in ("res", "ni", "ad"))


def test_layout_does_not_depend_on_insertion_order():
    g1 = _graph()
    g2 = nx.Graph()
    g2.graph.update(g1.graph)
    g2.add_nodes_from(sorted(g1.nodes(data=True), reverse=True))
    g2.add_edges_from(sorted(g1.edges(data=True), reverse=True))
    a = apply_question_focus(g1, {"res", "ni", "ad"})
    b = apply_question_focus(g2, {"res", "ni", "ad"})
    assert {n: a.nodes[n]["pos"] for n in a} == {n: b.nodes[n]["pos"] for n in b}
    assert a.nodes["res"]["is_anchor"] and a.nodes["res"]["focus_core"]


def test_rebuild_keeps_user_additions_and_falls_back_without_anchors(tmp_path):
    from webapp.callbacks import graph_utils

    path = tmp_path / "g.pkl"
    path.write_bytes(pickle.dumps(_graph()))
    focus = graph_utils.rebuild_graph(1, [0, 20], "html", graph_path=str(path), view="focus")
    assert focus.graph["view"] == "focus" and "far" not in focus
    kept = graph_utils.rebuild_graph(
        1, [0, 20], "html", graph_path=str(path), view="focus", keep_nodes={"far"}
    )
    assert "far" in kept and not kept.nodes["far"]["focus_core"]

    path2 = tmp_path / "pmids.pkl"
    g = _graph(query=None)
    g.graph["build_provenance"] = {}
    path2.write_bytes(pickle.dumps(g))
    full = graph_utils.rebuild_graph(1, [0, 20], "html", graph_path=str(path2), view="focus")
    assert full.graph.get("focus_unavailable") and full.number_of_nodes() == g.number_of_nodes()


def test_focus_preserves_high_support_pathways_and_mechanism_hubs():
    g = nx.Graph()
    g.graph["query"] = "herbal compounds in alzheimer's disease"
    g.add_node("ad", **_node("alzheimer's disease", n_articles=20, type_="Disease"))
    # Five strong default neighbors push nrf2 and mapk outside top_k=5 unless hub/pathway fill runs
    for i in range(5):
        nid = f"top{i}"
        g.add_node(nid, **_node(f"topgene{i}", n_articles=3, type_="Gene"))
        g.add_edge("ad", nid, edge_weight=10 - i, type="node", relations={"1": {"activates"}})
    g.add_node("nrf2", **_node("nrf2", n_articles=10, type_="Gene"))
    g.add_edge("ad", "nrf2", edge_weight=1, type="node", relations={"1": {"associated_with"}})
    g.add_node("mapk", **_node("mapk signaling pathway", n_articles=2, type_="Pathway"))
    g.add_edge("ad", "mapk", edge_weight=0.5, type="node", relations={"1": {"associated_with"}})

    nodes = focus_node_set(g, {"ad"}, top_k=5)
    assert "nrf2" in nodes
    assert "mapk" in nodes


def test_anchors_prune_subsumed_generic_and_incidental_species():
    g = nx.Graph()
    g.graph["query"] = "liver cancer and ferroptosis in patients"
    g.add_node("liver_cancer", **_node("liver cancer", n_articles=10, type_="Disease"))
    g.add_node("cancer", **_node("cancer", n_articles=50, type_="Disease"))
    g.add_node("ferroptosis", **_node("ferroptosis", n_articles=12, type_="BiologicalProcess"))
    g.add_node("patients", **_node("patients", n_articles=80, type_="Species"))

    anchors = find_question_anchors(g)
    assert anchors == {"liver_cancer", "ferroptosis"}


def test_focus_excludes_generic_nodes_and_preserves_medicinal_plants():
    g = nx.Graph()
    g.add_node("ad", **_node("alzheimer's disease", n_articles=20, type_="Disease"))
    for nid, name, ntype, w in [
        ("patients", "patients", "Species", 99),
        ("tumor", "tumor", "Phenotype", 90),
        ("cell_death", "cell death", "BiologicalProcess", 85),
        ("herb", "herb", "Chemical", 80),
        ("gene_expr", "gene expression", "BiologicalProcess", 75),
        ("ginkgo", "Ginkgo biloba", "Species", 30),
        ("nrf2", "Nrf2", "Gene", 25),
        ("yokukansan", "yokukansan", "Chemical", 20),
    ]:
        g.add_node(nid, **_node(name, n_articles=10, type_=ntype))
        g.add_edge("ad", nid, edge_weight=w, type="node", relations={"1": {"associated_with"}})

    assert not is_generic_node(g.nodes["ginkgo"], "ginkgo")
    nodes = focus_node_set(g, {"ad"}, top_k=5)
    assert {"ginkgo", "nrf2", "yokukansan"} <= nodes
    for bad in ("patients", "tumor", "cell_death", "herb", "gene_expr"):
        assert bad not in nodes


def test_focus_falls_back_when_anchor_has_only_generic_neighbors():
    g = nx.Graph()
    g.add_node("only_anc", **_node("rare metabolite", n_articles=2, type_="Chemical"))
    g.add_node("patients", **_node("patients", n_articles=10, type_="Species"))
    g.add_edge("only_anc", "patients", edge_weight=3, type="node", relations={"1": {"associated_with"}})

    nodes = focus_node_set(g, {"only_anc"}, top_k=5)
    assert nodes == {"only_anc", "patients"}


def test_radial_layout_separates_same_ring_nodes_and_keeps_single_anchor_at_center():
    g = nx.Graph()
    g.add_node("ad", **_node("alzheimer's disease", n_articles=30, type_="Disease"))
    ring_names = [
        ("n1", "neurofibrillary tangles"),
        ("n2", "cognitive impairment"),
        ("n3", "tau protein"),
        ("n4", "bace1 enzyme"),
        ("n5", "mir-132-3p"),
        ("n6", "mitochondrial defects"),
    ]
    for nid, label in ring_names:
        g.add_node(nid, **_node(label, n_articles=10, type_="Gene"))
        g.add_edge("ad", nid, edge_weight=5, type="node", relations={"1": {"associated_with"}})
    # Add same-ring links to exercise barycenter crossing reduction + constrained relaxation
    g.add_edges_from([("n1", "n2"), ("n2", "n3"), ("n4", "n5"), ("n5", "n6")])

    pos = radial_layout(g, {"ad"})
    assert pos["ad"] == (0.0, 0.0)
    pts = [pos[nid] for nid, _ in ring_names]
    min_pair = min(
        math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
        for i in range(len(pts))
        for j in range(i + 1, len(pts))
    )
    assert min_pair > 90.0
    assert min(math.hypot(*pos[nid]) for nid, _ in ring_names) > 120.0
