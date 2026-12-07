import networkx as nx

from webapp.callbacks.chat_callbacks import _extract_topology_paths_from_response


def test_extract_topology_paths_with_existing_twohop():
    # Existing paths are retained only when their edges exist in the graph.
    resp = {
        "twohop_paths": [
            {"path": ["1", "2", "3"], "names": ["A", "B", "C"], "hop_count": 2, "score": 0.9}
        ]
    }
    G = nx.Graph()
    G.add_edges_from([("1", "2"), ("2", "3")])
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


def test_extract_topology_paths_from_layer2_layer3_text():
    G = nx.Graph()
    G.add_node("m1", name="miR-21-5p")
    G.add_node("p1", name="PTEN")
    G.add_node("o1", name="Osteoclastogenesis")
    G.add_edge("m1", "p1")
    G.add_edge("p1", "o1")

    llm_text = """
## 直接文獻證據
- 相關文獻 PMID: 12345678

## 關聯推論 / 推測假說
**假說：** miR-21-5p 可能調控 Osteoclastogenesis
**圖譜路徑：** miR-21-5p → PTEN → Osteoclastogenesis

## 因果生物機制假說
- **因果路徑**: `miR-21-5p` —[downregulates]→ `PTEN` —[inhibits]→ `Osteoclastogenesis`
"""
    resp = {"message": llm_text}
    paths = _extract_topology_paths_from_response(G, resp, cited_pmids=["12345678"])

    assert len(paths) >= 1
    names_lists = [p["names"] for p in paths]
    assert any(
        names == ["miR-21-5p", "PTEN", "Osteoclastogenesis"] for names in names_lists
    )


def test_create_message_component_renders_path_focus_btn():
    from webapp.components.chat import create_message_component

    content = """
## 關聯推論 / 推測假說
**圖譜路徑：** miR-21 → PTEN → Bone Loss
"""
    # 1. Automatic extraction from content
    comp = create_message_component("assistant", content, msg_id="test_msg_1")
    comp_str = str(comp)
    assert "path-focus-btn" in comp_str
    assert "Focus Network Path" in comp_str or "聚焦網絡路徑" in comp_str or "聚焦網路路徑" in comp_str

    # 2. Explicit paths provided
    explicit_paths = [
        {"path": ["nodeA", "nodeB"], "names": ["GeneA", "GeneB"], "hop_count": 1}
    ]
    comp2 = create_message_component(
        "assistant", "Here is the answer", msg_id="test_msg_2", paths=explicit_paths
    )
    comp2_str = str(comp2)
    assert "path-focus-btn" in comp2_str
    assert "GeneA → GeneB" in comp2_str
