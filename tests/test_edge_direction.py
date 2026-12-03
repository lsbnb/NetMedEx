"""Directed edges keep their direction through node merges."""

import networkx as nx

from netmedex.cytoscape_js import create_cytoscape_edge
from netmedex.edge_direction import edge_source_node
from netmedex.normalization import normalize_knowledge_graph


class _Embeddings:
    """Orthogonal embeddings: nothing is similar enough to merge by vector."""

    provider = "test"

    def get_embeddings(self, texts):
        return [[1.0 if i == j else 0.0 for j in range(len(texts))] for i in range(len(texts))]


def _node(G, n, name, typ, mesh):
    G.add_node(n, _id=n, name=name, type=typ, mesh=mesh, pmids={"1"}, aliases={name})


def _edge(G, u, v, src, rel):
    G.add_edge(u, v, _id=f"{u}-{v}", type="semantic", relations={"1": {rel}}, pmids={"1"},
               edge_width=1, confidences={"1": {rel: 0.9}}, source_id=src)


def _graph():
    G = nx.Graph()
    _node(G, "se nanoparticle_chemical", "se nanoparticle", "Chemical", "-")
    _node(G, "bilosome_chemical", "bilosome", "Chemical", "-")
    _node(G, "MESH:D1_Disease", "neuroinflammation", "Disease", "MESH:D1")
    _node(G, "MESH:D2_Disease", "dementia", "Disease", "MESH:D2")
    _edge(G, "MESH:D1_Disease", "se nanoparticle_chemical", "se nanoparticle_chemical", "ameliorates")
    _edge(G, "bilosome_chemical", "MESH:D2_Disease", "bilosome_chemical", "ameliorates")
    return G


def test_entities_without_an_identifier_are_not_merged():
    G = normalize_knowledge_graph(_graph(), _Embeddings())
    assert {"se nanoparticle_chemical", "bilosome_chemical"} <= set(G.nodes)


def test_merge_moves_the_edge_source_to_the_kept_node():
    G = _graph()
    G.nodes["bilosome_chemical"]["mesh"] = "MESH:C9"
    G.nodes["se nanoparticle_chemical"]["mesh"] = "MESH:C9"  # same identifier: merged
    H = normalize_knowledge_graph(G, _Embeddings())
    for u, v, d in H.edges(data=True):
        assert d["source_id"] in (u, v)
        assert H.nodes[d["source_id"]]["type"] == "Chemical"


def test_source_merged_away_in_an_old_graph_is_recovered():
    G = _graph()
    # Saved graph from before the fix: the chemical was merged into another
    # node but the edge still names the old id.
    G = nx.relabel_nodes(G, {"se nanoparticle_chemical": "camp_chemical"})
    G.nodes["camp_chemical"]["_id"] = "camp_chemical"
    assert edge_source_node(G, "MESH:D1_Disease", "camp_chemical") == "camp_chemical"
    e = create_cytoscape_edge(("MESH:D1_Disease", "camp_chemical", G.edges["MESH:D1_Disease", "camp_chemical"]), G)
    assert (e["data"]["source"], e["data"]["target"]) == ("camp_chemical", "MESH:D1_Disease")
    assert e["data"]["is_directional"]


def test_unrecoverable_source_draws_no_arrow():
    G = _graph()
    G.edges["MESH:D1_Disease", "se nanoparticle_chemical"]["source_id"] = "mystery_gene"
    edge = ("MESH:D1_Disease", "se nanoparticle_chemical", G.edges["MESH:D1_Disease", "se nanoparticle_chemical"])
    assert edge_source_node(G, edge[0], edge[1]) is None
    assert "is_directional" not in create_cytoscape_edge(edge, G)["data"]


def test_bridge_path_labels_follow_edge_direction():
    """Pills read A ← B → C when B acts on both ends, as the canvas arrows do."""
    from webapp.callbacks.node_connect import chain_label

    G = nx.Graph()
    _node(G, "ad", "alzheimer's disease", "Disease", "MESH:D1")
    _node(G, "pc", "phytocannabinoid", "Chemical", "MESH:C1")
    _node(G, "nd", "neurodegeneration", "Disease", "MESH:D2")
    _node(G, "ni", "neuroinflammation", "Disease", "MESH:D3")
    _edge(G, "ad", "pc", "pc", "treats")
    _edge(G, "pc", "nd", "pc", "treats")
    _edge(G, "ad", "ni", "ad", "associated_with")
    G.add_edge("ni", "nd", pmids={"1"}, edge_width=1)  # co-mention only
    label, tip = chain_label(G, ["ad", "pc", "nd"])
    assert label == "alzheimer's disease ← phytocannabinoid → neurodegeneration"
    assert tip.startswith("phytocannabinoid treats alzheimer's disease")
    assert chain_label(G, ["ad", "ni", "nd"])[0] == (
        "alzheimer's disease — neuroinflammation — neurodegeneration"
    )
