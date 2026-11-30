"""Path specificity, cross-paper bridges and evidence weighting in GraphRetriever."""

import networkx as nx

from netmedex.graph_rag import GraphRetriever


def _edge(g, u, v, by_paper: dict[str, tuple[str, str]], study_type="Human"):
    """by_paper: {pmid: (relation, quote)}"""
    g.add_edge(
        u,
        v,
        relations={p: {rel} for p, (rel, _) in by_paper.items()},
        evidences={p: {rel: quote} for p, (rel, quote) in by_paper.items()},
        confidences={p: {rel: 0.95} for p, (rel, _) in by_paper.items()},
        mechanism_events={p: {rel: {"study_type": study_type, "source_id": u}} for p, (rel, _) in by_paper.items()},
        source_id=u,
        edge_weight=1.0,
    )


def _graph() -> nx.Graph:
    """10 articles. "disease" is a background node (9/10 articles); geneA, geneB, geneC are
    specific. geneA -> geneB is reported by p1, geneB -> geneC by p2 (a cross-paper bridge)."""
    g = nx.Graph()
    g.graph["pmid_title"] = {f"p{i}": f"title {i}" for i in range(10)}
    for node, n_articles in (("geneA", 2), ("geneB", 2), ("geneC", 1), ("disease", 9)):
        g.add_node(node, name=node.lower(), type="Gene" if node.startswith("gene") else "Disease",
                   num_articles=n_articles, pmids=[f"p{i}" for i in range(n_articles)])
    _edge(g, "geneA", "geneB", {"p1": ("activates", "geneA activates geneB in patient cells.")})
    _edge(g, "geneB", "geneC", {"p2": ("activates", "geneB activates geneC in tumour tissue.")})
    _edge(g, "disease", "geneA", {
        "p3": ("associated_with", "disease is associated with geneA."),
        "p4": ("associated_with", "disease is associated with geneA in a cohort."),
    })
    for i in range(5, 10):
        other = f"noise{i}"
        g.add_node(other, name=other, type="Gene", num_articles=1, pmids=[f"p{i}"])
        _edge(g, "disease", other, {f"p{i}": ("associated_with", f"disease is associated with {other}.")})
    return g


def test_background_node_is_not_a_traversal_start(monkeypatch):
    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    monkeypatch.setenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "1")
    gr = GraphRetriever(_graph())
    assert gr._is_background_node("disease") and not gr._is_background_node("geneA")
    records = gr._extract_top_k_paths(["disease", "geneA"], query="How does geneA affect disease?",
                                      max_hops=2, top_k=60, include_anchor_details=True)
    assert records and all(r["path"][0] == "geneA" for r in records)


def test_cross_paper_bridge_is_flagged_selected_and_labelled(monkeypatch):
    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    monkeypatch.setenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "1")
    gr = GraphRetriever(_graph())
    assert gr._is_cross_paper_bridge(["geneA", "geneB", "geneC"])
    assert not gr._is_cross_paper_bridge(["geneA", "geneB"])
    text, paths = gr.get_subgraph_context_with_paths(["geneA"], query="What does geneA regulate?")
    bridge = next(p for p in paths if p["node_ids"] == ["geneA", "geneB", "geneC"])
    assert bridge["cross_paper_bridge"] and bridge["retrieval_safe"]
    assert bridge["edge_pmid_sets"] == [["p1"], ["p2"]] and bridge["edge_support_counts"] == [1, 1]
    assert "CROSS-PAPER BRIDGE" in text


def test_support_count_marker(monkeypatch):
    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    monkeypatch.setenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "1")
    gr = GraphRetriever(_graph())
    assert "{SUPPORT: 2 papers: PMID:p3, PMID:p4}" in gr._format_path(["disease", "geneA"])
    assert "{SUPPORT: 1 paper}" in gr._format_path(["geneA", "geneB"])


def test_hub_middle_is_penalised_and_small_graphs_are_left_alone():
    gr = GraphRetriever(_graph())
    assert gr._middle_specificity("geneC") == 1.0  # 10% of articles: no penalty
    assert gr._middle_specificity("geneB") == 0.875  # 20%: 1 - (0.2 - 0.1) * 1.25
    assert gr._middle_specificity("disease") == GraphRetriever.MIDDLE_SPECIFICITY_FLOOR
    small = nx.Graph()
    small.graph["pmid_title"] = {"p1": "t"}
    small.add_node("x", name="x", type="Gene", num_articles=1)
    assert GraphRetriever(small)._document_frequencies() == {}


def test_relation_intent_cues():
    assert "treats" in GraphRetriever._requested_relation_types("Which drugs treat glioma?")
    assert "inhibits" in GraphRetriever._requested_relation_types("Does X inhibit mTOR?")
    assert GraphRetriever._requested_relation_types("What is X?") == set()


def test_bridge_quota_replaces_tier_c_first():
    def path(rank, tier, bridge=False, hops=1):
        return {"candidate_rank": rank, "gate_tier": tier, "claim_safe": tier == "A",
                "retrieval_safe": tier in {"A", "B"}, "node_ids": list(range(hops + 1)),
                "cross_paper_bridge": bridge, "middle_node_specific": True, "anchor_features": {}}

    candidates = [path(i, "A") for i in range(1, 19)] + [path(19, "C"), path(20, "C"),
                                                          path(70, "B", bridge=True, hops=2)]
    selected, _, _ = GraphRetriever._select_gated_candidate_paths(candidates, bridge_limit=5)
    assert len(selected) == 20
    assert any(p["candidate_rank"] == 70 and p["bridge_added"] for p in selected)
    assert sum(p["gate_tier"] == "C" for p in selected) == 1  # one tier-C path displaced
    plain, _, _ = GraphRetriever._select_gated_candidate_paths(candidates)
    assert not any(p["candidate_rank"] == 70 for p in plain)


def test_disable_flag_restores_previous_behaviour(monkeypatch):
    monkeypatch.setenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", "1")
    gr = GraphRetriever(_graph())
    text, _ = gr.get_subgraph_context_with_paths(["geneA"], query="What does geneA regulate?")
    assert "CROSS-PAPER BRIDGE" not in text and "{SUPPORT:" not in text
    records = gr._extract_top_k_paths(["disease", "geneA"], query="How does geneA affect disease?",
                                      max_hops=2, top_k=60, include_anchor_details=True)
    assert any(r["path"][0] == "disease" for r in records)


class _FakeRag:
    def __init__(self, ranked):
        self.ranked = ranked
        self.documents = {p: object() for p in ["a", "b", "c", "d", "x", "y"]}

    def search(self, query, top_k, preferred_pmids=None):
        return self.ranked[:top_k]

    def format_context(self, results):
        return "ctx", [p for p, _ in results]


def _session(ranked):
    from netmedex.chat import ChatSession

    s = ChatSession.__new__(ChatSession)
    s.rag = _FakeRag(ranked)
    s.graph_retriever = GraphRetriever(_graph())
    return s


def test_bridge_papers_are_appended_after_the_untouched_top_k(monkeypatch):
    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    monkeypatch.setenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "1")
    s = _session([("a", 0.9), ("b", 0.8), ("c", 0.7), ("d", 0.6)])
    paths = [{"cross_paper_bridge": True, "retrieval_safe": True, "edge_pmids": [["x"], ["b"]]},
             {"cross_paper_bridge": True, "retrieval_safe": False, "edge_pmids": [["y"], ["y"]]},
             {"cross_paper_bridge": False, "retrieval_safe": True, "edge_pmids": [["y"]]}]
    assert s._bridge_pmids(paths) == ["x", "b"]
    _, used = s._context_with_bridge_papers("q", 4, set(), s._bridge_pmids(paths))
    assert used == ["a", "b", "c", "d", "x"]  # top 4 kept; "b" is already in it, "x" is appended


def test_bridge_injection_is_off_with_the_ablation_flag(monkeypatch):
    monkeypatch.setenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", "1")
    s = _session([("a", 0.9)])
    assert s._bridge_pmids([{"cross_paper_bridge": True, "retrieval_safe": True, "edge_pmids": [["x"], ["y"]]}]) == []


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", raising=False)
    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    gr = GraphRetriever(_graph())
    assert not gr._specificity_enabled()
    text, _ = gr.get_subgraph_context_with_paths(["geneA"], query="What does geneA regulate?")
    assert "CROSS-PAPER BRIDGE" not in text and "{SUPPORT:" not in text
    s = _session([("a", 0.9)])
    assert s._bridge_pmids([{"cross_paper_bridge": True, "retrieval_safe": True, "edge_pmids": [["x"], ["y"]]}]) == []


def test_prompt_rules_only_when_enabled(monkeypatch):
    from netmedex.chat import ChatSession

    monkeypatch.delenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", raising=False)
    s = ChatSession(None, None, graph_retriever=GraphRetriever(_graph()), topic="t")
    monkeypatch.delenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", raising=False)
    off = s._build_messages("q", "ctx")[0]["content"]
    monkeypatch.setenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "1")
    on = s._build_messages("q", "ctx")[0]["content"]
    assert "SUPPORT: N papers" not in off and "abstracts do not cover them" not in off
    assert "SUPPORT: N papers" in on and "abstracts do not cover them" in on
