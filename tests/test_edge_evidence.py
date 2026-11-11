"""Evidence-strength filter (Graph tab): score, ranks, and rebuild consistency."""

import networkx as nx

from netmedex.edge_evidence import (
    annotate_evidence_ranks,
    edge_evidence_profile,
    remove_weak_evidence_edges,
)


def _sem(confidences):
    return {"type": "semantic", "confidences": confidences, "relations": {p: set(r) for p, r in confidences.items()}}


def test_more_papers_beat_one_confident_sentence():
    single = edge_evidence_profile(_sem({"1": {"inhibits": 0.99}}))
    multi = edge_evidence_profile(_sem({str(i): {"inhibits": 0.85} for i in range(5)}))
    assert multi["n_support"] == 5 and single["n_support"] == 1
    assert multi["score"] > single["score"]


def test_disagreeing_papers_and_vague_relations_score_lower():
    agree = edge_evidence_profile(_sem({"1": {"inhibits": 0.9}, "2": {"inhibits": 0.9}}))
    split = edge_evidence_profile(_sem({"1": {"inhibits": 0.9}, "2": {"activates": 0.9}}))
    vague = edge_evidence_profile(_sem({"1": {"associated_with": 0.9}, "2": {"associated_with": 0.9}}))
    assert agree["score"] > split["score"]
    assert agree["score"] > vague["score"]


def test_primary_relation_prefers_most_papers():
    p = edge_evidence_profile(
        _sem({"1": {"treats": 0.85}, "2": {"treats": 0.86}, "3": {"associated_with": 0.99}})
    )
    assert p["primary_relation"] == "treats"
    assert p["n_support"] == 2 and p["n_papers"] == 3


def test_non_semantic_edges_are_not_scored():
    assert edge_evidence_profile({"type": "node", "relations": {"1": {"co-mention"}}}) is None


def _graph():
    g = nx.Graph()
    # Saturated LLM confidences (0.8-0.97) as seen in real graphs; support varies.
    g.add_edge("a", "b", **_sem({str(i): {"inhibits": 0.9} for i in range(6)}))
    g.add_edge("a", "c", **_sem({"1": {"inhibits": 0.95}, "2": {"inhibits": 0.9}}))
    g.add_edge("a", "d", **_sem({"1": {"activates": 0.97}}))
    g.add_edge("a", "e", **_sem({"1": {"associated_with": 0.8}}))
    g.add_edge("x", "y", type="node", relations={"1": {"co-mention"}})
    return g


def test_ranks_spread_even_when_confidence_is_saturated():
    g = _graph()
    assert annotate_evidence_ranks(g) == 4
    ranks = sorted(g.edges[e]["evidence_rank"] for e in [("a", "b"), ("a", "c"), ("a", "d"), ("a", "e")])
    assert ranks == [0.0, 0.25, 0.5, 0.75]
    assert g.edges["a", "e"]["evidence_rank"] == 0.0  # vague single-paper edge is weakest
    assert g.edges["a", "b"]["evidence_rank"] == 0.75  # six-paper edge is strongest
    assert "evidence_rank" not in g.edges["x", "y"]


def test_every_slider_step_hides_edges_and_spares_cooccurrence():
    for fraction, expected_semantic_left in [(0.25, 3), (0.5, 2), (0.75, 1)]:
        g = _graph()
        annotate_evidence_ranks(g)
        remove_weak_evidence_edges(g, fraction)
        semantic_left = sum(1 for *_, a in g.edges(data=True) if a.get("type") == "semantic")
        assert semantic_left == expected_semantic_left
        assert g.has_edge("x", "y")


def test_backend_removal_matches_browser_rule():
    """rebuild_graph removes rank < X and the browser hides rank < X over the same
    full-graph ranks, so the two filters never compound."""
    g = _graph()
    annotate_evidence_ranks(g)
    browser_hidden = {e for e in g.edges if g.edges[e].get("evidence_rank", 1) < 0.5}
    remove_weak_evidence_edges(g, 0.5)
    assert not any(g.has_edge(*e) for e in browser_hidden)
    assert all(g.edges[e].get("evidence_rank", 1) >= 0.5 for e in g.edges)
