import networkx as nx
import pytest

from webapp.callbacks.chat_callbacks import _extract_topology_paths_from_response


def test_extract_topology_paths_with_existing_twohop():
    # If response already has twohop_paths, returns them directly
    resp = {
        "twohop_paths": [
            {"path": ["1", "2", "3"], "names": ["A", "B", "C"], "hop_count": 2, "score": 0.9}
        ]
    }
    G = nx.Graph()
    paths = _extract_topology_paths_from_response(G, resp, cited_pmids=["12345678"])
    assert len(paths) == 1
    assert paths[0]["names"] == ["A", "B", "C"]


def test_extract_topology_paths_synthesized_from_pmid_edges():
    # If twohop_paths is empty, synthesizes 1-hop paths from graph edges supported by cited PMIDs
    G = nx.Graph()
    G.add_node("node1", name="EGFR")
    G.add_node("node2", name="Gefitinib")
    G.add_edge("node1", "node2", id="e1", pmids=["11111111", "22222222"])

    resp = {"sources": ["11111111"]}
    paths = _extract_topology_paths_from_response(G, resp, cited_pmids=["11111111"])

    assert len(paths) == 1
    assert paths[0]["hop_count"] == 1
    assert set(paths[0]["names"]) == {"EGFR", "Gefitinib"}
    assert paths[0]["edge_id"] == "e1"


def test_extract_topology_paths_from_query_entities():
    # If no PMIDs match edges, checks entities mentioned in query
    G = nx.Graph()
    G.add_node("node_met", name="Metformin")
    G.add_node("node_ampk", name="AMPK")
    G.add_edge("node_met", "node_ampk", id="e_met_ampk")

    resp = {}
    paths = _extract_topology_paths_from_response(
        G, resp, cited_pmids=[], search_query="What role does Metformin play?"
    )

    assert len(paths) >= 1
    assert "Metformin" in paths[0]["names"]
