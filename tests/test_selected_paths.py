"""Paths the user picked in Path Finder reach NEXIA hop by hop.

docs/DESIGN_PATHS_TO_NEXIA_ZH.md: the browser sends ``selected_paths`` (graph node ids);
Chat adds a USER-SELECTED PATHS block with each hop's relation, direction, PMID and quote,
appends at most 6 hop papers after the untouched Top-K, and only does so when the
question is about the paths (view synthesis, "these paths", or a path entity named).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import networkx as nx
import pytest

from netmedex.chat import ChatSession, _mentions_path_entity, _refers_to_selected_paths
from netmedex.graph_rag import GraphRetriever

SENT_A = (
    "Acitretin was shown to induce the expression of ADAM 10 gene, the alpha-secretase "
    "that decreases amyloid-beta production."
)
SENT_B = "Circulating levels of let-7g-5p, miR-107, and miR-144-3p were associated with diet quality."
SENT_C = "A prediction model comprising these five miRNAs showed outstanding accuracy to discriminate aMCI."


def _edge(graph, u, v, pmid, relation, quote, confidence, source=None):
    graph.add_edge(
        u,
        v,
        edge_weight=1.0,
        relations={pmid: {relation}},
        evidences={pmid: {relation: quote}} if quote else {},
        confidences={pmid: {relation: confidence}},
        source_id=source,
    )


def _graph():
    graph = nx.Graph()
    for node_id, name, kind in (
        ("MESH:D017255_Chemical", "acitretin", "Chemical"),
        ("102_Gene", "adam 10", "Gene"),
        ("351_Gene", "abeta", "Gene"),
        ("406901_Gene", "mir-107", "Gene"),
        ("amci_Disease", "amci", "Disease"),
        ("7157_Gene", "tp53", "Gene"),
    ):
        graph.add_node(node_id, name=name, type=kind, pmids=set())
    _edge(graph, "MESH:D017255_Chemical", "102_Gene", "37212107", "upregulates", SENT_A, 0.9,
          source="MESH:D017255_Chemical")
    _edge(graph, "102_Gene", "351_Gene", "37212107", "decreases", SENT_A, 0.85, source="102_Gene")
    _edge(graph, "351_Gene", "406901_Gene", "37686720", "related_to", SENT_B, 0.6)
    _edge(graph, "406901_Gene", "amci_Disease", "34366343", "associated_with", SENT_C, 0.9)
    return graph


PATH = {
    "raw": ["MESH:D017255_Chemical", "102_Gene", "351_Gene", "406901_Gene", "amci_Disease"],
    "names": ["acitretin", "adam 10", "abeta", "mir-107", "amci"],
    "source": "find_paths",
}


# ---------------------------------------------------------------------------
# describe_selected_paths / block
# ---------------------------------------------------------------------------


def test_cross_paper_chain_with_same_sentence_hops_and_weakest_hop():
    (path,) = GraphRetriever(_graph()).describe_selected_paths([PATH])
    assert path["cross_paper"] is True
    assert path["single_paper_pmids"] == []
    assert [h["pmid"] for h in path["hops"]] == ["37212107", "37212107", "37686720", "34366343"]
    assert [h["directional"] for h in path["hops"]] == [True, True, False, False]
    assert path["same_sentence"] == [{"hops": [1, 2], "pmid": "37212107"}]
    # Both later hops are associations; hop 3 has the lower confidence.
    assert path["weakest_hop"] == {"hop": 3, "reason": "association only"}


def test_block_lists_every_hop_with_evidence_and_rules():
    retriever = GraphRetriever(_graph())
    block = retriever.format_selected_paths_block(retriever.describe_selected_paths([PATH]))
    assert block.startswith("USER-SELECTED PATHS")
    assert "P1 [4 hops; cross-paper chain: no single paper reports every hop]" in block
    assert "Hop 1: acitretin --[upregulates, DIRECTIONAL]--> adam 10 [PMID:37212107]" in block
    assert "Hop 2: adam 10 --[decreases, DIRECTIONAL]--> abeta [PMID:37212107] " \
           "{EVIDENCE: (same sentence as Hop 1)}" in block
    assert "Hop 3: abeta --[related_to, SYMMETRIC]--> mir-107 [PMID:37686720]" in block
    assert "Same sentence: Hop 1 and Hop 2 are read off one sentence of PMID:37212107" in block
    assert "Weakest hop: Hop 3 (association only)." in block
    assert "USER-SELECTED PATH RULES:" in block
    assert block.count(SENT_A[:40]) == 1  # the shared quote is printed once


def test_single_paper_chain():
    retriever = GraphRetriever(_graph())
    (path,) = retriever.describe_selected_paths([{"raw": PATH["raw"][:3]}])
    assert path["single_paper_pmids"] == ["37212107"]
    assert path["cross_paper"] is False
    block = retriever.format_selected_paths_block([path])
    assert "single-paper chain: PMID:37212107 reports every hop" in block


def test_recorded_direction_is_kept_when_walking_backwards():
    retriever = GraphRetriever(_graph())
    (path,) = retriever.describe_selected_paths([{"raw": ["351_Gene", "102_Gene"]}])
    hop = path["hops"][0]
    assert (hop["u_name"], hop["v_name"], hop["reversed"]) == ("adam 10", "abeta", True)
    assert "opposite to the path order" in retriever.format_selected_paths_block([path])


def test_missing_edge_and_node_are_marked_without_evidence():
    retriever = GraphRetriever(_graph())
    (path,) = retriever.describe_selected_paths(
        [{"raw": ["102_Gene", "7157_Gene", "gone_Gene"], "names": ["adam 10", "tp53", "ghost"]}]
    )
    assert [h["missing"] for h in path["hops"]] == [True, True]
    assert path["cross_paper"] is False and path["single_paper_pmids"] == []
    assert path["weakest_hop"]["reason"] == "no edge in the current graph"
    block = retriever.format_selected_paths_block([path])
    assert "incomplete: 2 hop(s) no longer in the graph" in block
    assert "tp53 --[no edge in the current graph]--> ghost {EVIDENCE: none}" in block


def test_hop_without_quote_is_the_weakest():
    graph = _graph()
    _edge(graph, "406901_Gene", "7157_Gene", "11111111", "inhibits", None, 0.99, source="406901_Gene")
    retriever = GraphRetriever(graph)
    (path,) = retriever.describe_selected_paths([{"raw": ["351_Gene", "406901_Gene", "7157_Gene"]}])
    assert path["weakest_hop"] == {"hop": 2, "reason": "no supporting sentence stored"}
    assert "{EVIDENCE: none (no supporting sentence stored)}" in retriever.format_selected_paths_block([path])


def test_at_most_ten_paths_and_short_paths_skipped():
    retriever = GraphRetriever(_graph())
    paths = [{"raw": ["102_Gene", "351_Gene"]}] * 12 + [{"raw": ["102_Gene"]}]
    assert len(retriever.describe_selected_paths(paths)) == 10
    assert retriever.describe_selected_paths([{"raw": ["102_Gene"]}, "bad", None]) == []


# ---------------------------------------------------------------------------
# Chat: when the block is used, and hop papers
# ---------------------------------------------------------------------------


def test_relevance_helpers():
    for q in ("請評估這些路徑", "這條路徑可靠嗎？", "Evaluate these paths", "Discuss this network"):
        assert _refers_to_selected_paths(q), q
    for q in ("What is the role of insulin?", "Which signaling pathway is involved?"):
        assert not _refers_to_selected_paths(q), q
    assert _mentions_path_entity(["acitretin", "mir-107"], "Does miR-107 matter in aMCI?")
    assert not _mentions_path_entity(["abeta"], "abetalipoproteinemia")
    assert not _mentions_path_entity(["ad"], "ad")  # too short to match safely


N_DOCS = 12


def _session(graph=None):
    graph = graph or _graph()
    retriever = GraphRetriever(graph)
    rag = MagicMock()
    pmids = ["37212107", "37686720", "34366343"] + [f"9{i:07d}" for i in range(N_DOCS)]
    rag.documents = {p: SimpleNamespace(weight=1.0) for p in pmids}
    rag.search.side_effect = lambda q, top_k=8, preferred_pmids=None: list(_RANKED)[:top_k]
    captured: dict = {}

    def _fmt(results, supplement_notes=None):
        captured["results"] = list(results)
        captured["notes"] = dict(supplement_notes or {})
        return "\n".join(f"PMID: {p}" for p, _ in results), [p for p, _ in results]

    def _get_context(q, top_k=8, preferred_pmids=None):
        captured["get_context"] = True
        return _fmt(rag.search(q, top_k=top_k, preferred_pmids=preferred_pmids))

    rag.format_context.side_effect = _fmt
    rag.get_context.side_effect = _get_context
    llm = MagicMock()
    llm.provider = "openai"
    llm.model = "gpt-4o-mini"
    llm.chat_completion_text.return_value = "Answer."
    llm.last_completion_finish_reason = "stop"
    session = ChatSession(rag, llm, graph_retriever=retriever, topic="acitretin and alzheimer")
    built: dict = {}
    original = session._build_messages

    def _spy(user_message, text_context, graph_context="", *args, **kwargs):
        built["graph_context"] = graph_context
        built["text_context"] = text_context
        return original(user_message, text_context, graph_context, *args, **kwargs)

    session._build_messages = _spy
    return session, captured, built


_RANKED = [(f"9{i:07d}", 1.0 - i * 0.01) for i in range(N_DOCS)]


VIEW = {"visible": PATH["raw"], "selected": [], "focused": [], "selected_paths": [PATH]}


@pytest.mark.parametrize(
    "question",
    [
        "請評估畫面上這些路徑",  # (b) refers to the paths
        "Is the evidence that acitretin acts through ADAM10 solid?",  # (c) names a path entity
        "請根據目前畫面上精選的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），直接回答我的研究問題。",  # (a)
    ],
)
def test_block_is_injected_when_the_question_is_about_the_paths(question):
    session, captured, built = _session()
    assert session.send_message(question, view_nodes=VIEW)["success"]
    assert "USER-SELECTED PATHS" in built["graph_context"]
    assert "USER-SELECTED PATH RULES:" in built["graph_context"]


def test_unrelated_question_gets_no_block_and_the_usual_context():
    session, captured, built = _session()
    assert session.send_message("What is the role of insulin in obesity?", view_nodes=VIEW)["success"]
    assert "USER-SELECTED PATHS" not in built["graph_context"]
    # No entity in the question: the existing displayed-network fallback applies, but no
    # paper is labelled as a selected-path hop.
    assert not any("selected path" in note for note in captured["notes"].values())


def test_no_paths_on_screen_keeps_the_prompt_unchanged():
    session, _, built = _session()
    view = {k: v for k, v in VIEW.items() if k != "selected_paths"}
    assert session.send_message("請評估畫面上這些路徑", view_nodes=view)["success"]
    assert "USER-SELECTED" not in built["graph_context"]
    assert "USER-SELECTED" not in session.system_prompt


def test_hop_papers_are_appended_after_the_untouched_top_k():
    session, captured, built = _session()
    assert session.send_message("請評估這些路徑", view_nodes=VIEW)["success"]
    results = captured["results"]
    ranked = [p for p, s in results if s is not None]
    appended = [p for p, s in results if s is None]
    assert ranked == [p for p, _ in _RANKED[:8]]
    assert appended == ["37212107", "37686720", "34366343"]
    notes = captured["notes"]
    assert notes["37212107"] == (
        "Hop 1 of selected path 1: acitretin —[upregulates]→ adam 10; "
        "Hop 2 of selected path 1: adam 10 —[decreases]→ abeta"
    )
    assert notes["34366343"].startswith("Hop 4 of selected path 1: mir-107")


def test_hop_papers_are_capped_and_skip_hops_already_supported():
    graph = nx.path_graph(10)
    for n in graph.nodes:
        graph.nodes[n].update(name=f"n{n}", type="Gene", pmids=set())
    for u, v in graph.edges:
        pmid = f"5000000{u}"
        graph.edges[u, v].update(
            relations={pmid: {"associated_with"}},
            evidences={pmid: {"associated_with": f"Sentence {u}."}},
            confidences={pmid: {"associated_with": 0.9}},
        )
    session, _, _ = _session(graph)
    session.rag.documents.update({f"5000000{u}": SimpleNamespace(weight=1.0) for u in range(9)})
    described = session.graph_retriever.describe_selected_paths([{"raw": [str(n) for n in range(10)]}])
    results, notes = session._append_selected_path_papers([("50000001", 1.0)], described)
    appended = [p for p, s in results if s is None]
    assert len(appended) == ChatSession.MAX_SELECTED_PATH_PAPERS == 6
    assert "50000001" not in appended  # hop 2 already supported by a Top-K paper
    assert appended == ["50000000", "50000002", "50000003", "50000004", "50000005", "50000006"]
    assert set(notes) == set(appended)


def test_path_nodes_survive_the_60_node_cap():
    graph = nx.Graph()
    hub_nodes = [f"hub{i}" for i in range(80)]
    for n in hub_nodes:
        graph.add_node(n, name=n, type="Gene")
    for i, u in enumerate(hub_nodes):
        for v in hub_nodes[i + 1 : i + 6]:
            graph.add_edge(u, v)
    for n in ("p1", "p2", "p3"):
        graph.add_node(n, name=n, type="Gene")
    graph.add_edge("p1", "p2")
    graph.add_edge("p2", "p3")
    session = ChatSession(MagicMock(), MagicMock(), graph_retriever=GraphRetriever(graph), topic="t")
    view = {"visible": hub_nodes + ["p1", "p2", "p3"]}
    shown = session._displayed_subnetwork(view)
    assert len(shown) == 60 and "p2" not in shown  # low degree: cut without a path
    shown = session._displayed_subnetwork({**view, "selected_paths": [{"raw": ["p1", "p2", "p3"]}]})
    assert len(shown) == 60 and {"p1", "p2", "p3"} <= set(shown)


def test_hop_papers_without_a_displayed_network_question():
    session, captured, built = _session()
    question = "Is the evidence that acitretin acts through ADAM10 solid?"
    assert session.send_message(question, view_nodes={"selected_paths": [PATH]})["success"]
    assert "USER-SELECTED PATHS" in built["graph_context"]
    results = captured["results"]
    assert [p for p, s in results if s is not None] == [p for p, _ in _RANKED[:8]]
    assert [p for p, s in results if s is None] == ["37212107", "37686720", "34366343"]
    assert captured["notes"]["37686720"] == "Hop 3 of selected path 1: abeta —[related_to]→ mir-107"


def test_shared_hops_across_paths_print_their_quote_once():
    retriever = GraphRetriever(_graph())
    paths = [PATH, {"raw": ["351_Gene", "406901_Gene", "amci_Disease"]}]
    block = retriever.format_selected_paths_block(retriever.describe_selected_paths(paths))
    assert block.count(SENT_B[:40]) == 1 and block.count(SENT_C[:40]) == 1
    assert "abeta --[related_to, SYMMETRIC]--> mir-107 [PMID:37686720] {EVIDENCE: (same hop as P1 Hop 3)}" in block
