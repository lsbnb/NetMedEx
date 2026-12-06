"""Tests for joining multiple saved Search History graphs."""

from __future__ import annotations

from types import SimpleNamespace

import networkx as nx

from netmedex.graph import load_graph, save_graph
from netmedex.graph_merge import merge_graphs, preview_join_stats, synthesize_joined_query
from netmedex.question_focus import find_question_anchors, focus_node_set, question_texts


def _sample_graph(query: str, lang: str = "English", shared_pmid: str = "1001", extra_pmid: str = "2001", extra_gene: str = "Curcumin", extra_type: str = "Chemical"):
    G = nx.Graph(
        query=query,
        question=query,
        language=lang,
        edge_method="semantic",
        weighting_method="freq",
        pmid_title={shared_pmid: "Shared Paper Title", extra_pmid: f"Paper for {extra_gene}"},
        pmid_abstract={shared_pmid: "TFEB regulates autophagy.", extra_pmid: f"{extra_gene} modulates TFEB."},
        pmid_metadata={
            shared_pmid: {"date": "2024 Jan", "citation_count": 12, "study_category": "Original"},
            extra_pmid: {"date": "2023 May", "citation_count": 5, "study_category": "Original"},
        },
    )
    G.add_node("7942_Gene", name="TFEB", type="Gene", pmids={shared_pmid, extra_pmid}, aliases=["tfeb"])
    G.add_node("GO:0006914_BiologicalProcess", name="autophagy", type="BiologicalProcess", pmids={shared_pmid})
    G.add_node(f"{extra_gene}_id", name=extra_gene, type=extra_type, pmids={extra_pmid})
    G.add_edge(
        "7942_Gene",
        "GO:0006914_BiologicalProcess",
        type="semantic",
        source_id="7942_Gene",
        relations={shared_pmid: ["activates"]},
        confidences={shared_pmid: 0.9},
        evidences={shared_pmid: "TFEB activates autophagy."},
    )
    G.add_edge(
        f"{extra_gene}_id",
        "7942_Gene",
        type="semantic",
        source_id=f"{extra_gene}_id",
        relations={extra_pmid: ["upregulates"]},
    )
    return G


def test_merge_graphs_deduplicates_pmids_tracks_shared_core_and_unpickles(tmp_path):
    g1 = _sample_graph("中草藥 TFEB 自噬", lang="Traditional Chinese", shared_pmid="1001", extra_pmid="2001", extra_gene="Curcumin")
    g2 = _sample_graph("漢方薬 TFEB オートファジー", lang="Japanese", shared_pmid="1001", extra_pmid="3001", extra_gene="Resveratrol")
    # Also test same-concept merging under different raw IDs across sessions
    g2.add_node("AUTOPHAGY_DUP", name="Autophagy", type="BiologicalProcess", pmids={"3001"})
    g2.add_edge("Resveratrol_id", "AUTOPHAGY_DUP", type="semantic", relations={"3001": ["induces"]})

    merged, stats = merge_graphs(
        [g1, g2],
        joined_query="TFEB 與自噬調控對神經退化之跨文獻整合分析",
        language="Traditional Chinese",
        mode="union",
    )

    # Deduplicated PMIDs: 1001 + 2001 + 3001 = 3 unique papers (1001 counted once)
    assert stats["articles"] == 3
    assert len(merged.graph["pmid_title"]) == 3
    assert merged.nodes["7942_Gene"]["num_articles"] == 3
    assert merged.nodes["7942_Gene"]["is_shared_core"] is True
    assert len(merged.nodes["7942_Gene"]["source_sessions"]) == 2
    assert merged.edges["7942_Gene", "GO:0006914_BiologicalProcess"]["is_shared_core"] is True
    assert merged.nodes["Curcumin_id"]["is_shared_core"] is False
    assert "source_queries" in merged.graph["build_provenance"]
    assert len(merged.graph["build_provenance"]["source_queries"]) == 2

    # Restricted unpickler compatibility round-trip
    out_pkl = tmp_path / "joined.pkl"
    save_graph(merged, out_pkl, "pickle")
    reloaded = load_graph(out_pkl)
    assert reloaded.number_of_nodes() == merged.number_of_nodes()
    assert reloaded.graph["input_type"] == "joined"


def test_merge_graphs_shared_mode_keeps_shared_core_and_multi_query_focus():
    g1 = _sample_graph("Curcumin TFEB", shared_pmid="1001", extra_pmid="2001", extra_gene="Curcumin")
    g2 = _sample_graph("Resveratrol autophagy", shared_pmid="1001", extra_pmid="3001", extra_gene="Resveratrol")

    merged_shared, stats = merge_graphs(
        [g1, g2],
        joined_query="Curcumin 與 Resveratrol 共同調控之核心網路",
        mode="shared",
    )
    assert set(merged_shared.nodes) == {"7942_Gene", "GO:0006914_BiologicalProcess"}
    assert stats["shared_nodes"] == 2

    qtexts = question_texts(merged_shared.graph)
    assert "Curcumin TFEB" in qtexts and "Resveratrol autophagy" in qtexts
    anchors = find_question_anchors(merged_shared)
    assert "7942_Gene" in anchors and "GO:0006914_BiologicalProcess" in anchors
    focused = focus_node_set(merged_shared, anchors)
    assert "7942_Gene" in focused


def test_preview_join_stats_and_synthesize_joined_query():
    g1 = _sample_graph("Query A", shared_pmid="1001", extra_pmid="2001", extra_gene="Curcumin")
    g2 = _sample_graph("Query B", shared_pmid="1001", extra_pmid="3001", extra_gene="Resveratrol")
    stats = preview_join_stats([g1, g2])
    assert stats["articles"] == 3
    assert stats["shared_nodes"] >= 2
    assert "TFEB" in stats["top_shared_names"]

    # Deterministic fallback when LLM unavailable
    q_fallback, used_llm = synthesize_joined_query(["中文查詢 A", "日文查詢 B"], llm_client=None)
    assert not used_llm
    assert "中文查詢 A" in q_fallback and "日文查詢 B" in q_fallback

    # Mocked LLM synthesis
    mock_llm = SimpleNamespace(
        client=object(),
        anthropic_client=None,
        chat_completion_text=lambda msgs, **kw: "「中草藥與漢方成分如何透過 TFEB 調控自噬改善神經退化？」",
    )
    q_llm, used_llm2 = synthesize_joined_query(
        ["中草藥與神經退化", "漢方薬と認知症"],
        llm_client=mock_llm,
        preferred_language="Traditional Chinese",
    )
    assert used_llm2 is True
    assert "TFEB" in q_llm and not q_llm.startswith("「")


def test_merge_graphs_preserves_english_pubtator_queries_for_cjk_question_focus():
    g1 = _sample_graph("中草藥對神經退化之影響", lang="Traditional Chinese", shared_pmid="1001", extra_pmid="2001", extra_gene="Curcumin")
    g1.graph["build_provenance"] = {"user_query": "中草藥對神經退化之影響", "pubtator_query": "curcumin TFEB autophagy"}
    g2 = _sample_graph("漢方薬と認知症の関連", lang="Japanese", shared_pmid="1001", extra_pmid="3001", extra_gene="Resveratrol")
    g2.graph["build_provenance"] = {"user_query": "漢方薬と認知症の関連", "pubtator_query": "resveratrol autophagy"}

    merged, _ = merge_graphs([g1, g2], joined_query="中草藥與漢方成分對神經退化之整合分析", language="Traditional Chinese")
    prov = merged.graph["build_provenance"]
    assert "curcumin TFEB autophagy" in prov["pubtator_query"]
    assert "resveratrol autophagy" in prov["pubtator_query"]
    anchors = find_question_anchors(merged)
    assert "7942_Gene" in anchors and "GO:0006914_BiologicalProcess" in anchors
