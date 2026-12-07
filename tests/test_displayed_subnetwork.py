"""Questions about "this graph" use the subnetwork shown in the Network panel."""

from unittest.mock import MagicMock

import networkx as nx

from netmedex.chat import ChatSession, _refers_to_displayed_graph


def _session(find=lambda q: []):
    graph = nx.Graph()
    for n in ("resveratrol", "sirt1", "mir-134", "neuroinflammation", "tau", "apoe"):
        graph.add_node(n, name=n, type="Gene")
    graph.add_edges_from([("resveratrol", "sirt1"), ("sirt1", "mir-134"), ("mir-134", "neuroinflammation")])
    retriever = MagicMock()
    retriever.graph = graph
    retriever.find_relevant_nodes.side_effect = find
    retriever.get_subgraph_context_with_paths.return_value = ("[DIRECTIONAL MECHANISTIC EDGES: YES]", [])
    rag = MagicMock()
    rag.documents = {}
    rag.get_context.return_value = ("", [])
    llm = MagicMock()
    llm.provider = "openai"
    llm.model = "gpt-4o-mini"
    llm.chat_completion_text.return_value = "Answer."
    llm.last_completion_finish_reason = "stop"
    s = ChatSession(rag, llm, graph_retriever=retriever, topic="resveratrol and alzheimer")
    return s, retriever


def _context_nodes(retriever):
    return list(retriever.get_subgraph_context_with_paths.call_args[0][0])


VIEW = {"visible": ["resveratrol", "sirt1", "mir-134", "neuroinflammation", "not-in-graph"], "focused": []}


def test_deictic_questions_are_recognised():
    for q in ("請由此圖來討論一下結果", "圖中有哪些機制", "Discuss this network", "この図から説明して",
              "What does the current subnetwork show?",
              "現在表示中のネットワークに基づいて考察してください", "현재 화면의 네트워크를 분석해 주세요"):
        assert _refers_to_displayed_graph(q), q
    for q in ("Resveratrol 如何調控 SIRT1？", "Which miRNAs regulate tau?"):
        assert not _refers_to_displayed_graph(q), q


def test_question_about_this_graph_uses_the_displayed_nodes():
    s, r = _session()
    assert s.send_message("Please discuss the results of this network", view_nodes=VIEW)["success"]
    assert _context_nodes(r) == ["resveratrol", "sirt1", "mir-134", "neuroinflammation"]


def test_named_entities_are_kept_alongside_the_displayed_nodes():
    s, r = _session(find=lambda q: ["tau"] if "tau" in q.lower() else [])
    s.send_message("What does this graph say about tau?", view_nodes=VIEW)
    nodes = _context_nodes(r)
    assert nodes[0] == "tau" and "mir-134" in nodes


def test_highlighted_nodes_win_over_the_whole_view():
    s, r = _session()
    s.send_message("Discuss this network", view_nodes={**VIEW, "focused": ["sirt1", "mir-134"]})
    assert _context_nodes(r) == ["sirt1", "mir-134"]


def test_entity_free_question_without_a_view_falls_back_to_the_topic():
    s, r = _session(find=lambda q: ["resveratrol"] if "resveratrol" in q else [])
    s.send_message("Please summarise the findings")
    assert _context_nodes(r) == ["resveratrol"]


def test_specific_question_ignores_the_view():
    s, r = _session(find=lambda q: ["tau"] if "tau" in q.lower() else [])
    s.send_message("Which miRNAs regulate tau?", view_nodes=VIEW)
    assert _context_nodes(r) == ["tau"]


def test_synthesize_from_view_uses_all_visible_nodes_despite_stale_focused():
    s, r = _session(find=lambda q: ["apoe"])
    view = {
        "visible": ["resveratrol", "sirt1", "mir-134", "neuroinflammation"],
        "selected": [],
        "focused": ["sirt1"],
    }
    prompt = (
        "請根據目前畫面上策展好的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），"
        "以不重複的精簡報告結構直接回答我的研究問題：「Resveratrol 的神經保護機制？」"
    )
    assert s.send_message(prompt, view_nodes=view)["success"]
    # Uses all 4 visible nodes (ignores stale focused and ignores off-view full-KG 'apoe')
    assert _context_nodes(r) == ["resveratrol", "sirt1", "mir-134", "neuroinflammation"]


def test_synthesize_from_view_uses_selected_nodes_when_user_selects():
    s, r = _session(find=lambda q: ["apoe"])
    view = {
        "visible": ["resveratrol", "sirt1", "mir-134", "neuroinflammation"],
        "selected": ["resveratrol", "sirt1"],
        "focused": ["mir-134"],
    }
    prompt = (
        "Based on the currently displayed curated subnetwork (all visible nodes, directional pathways, "
        "bridges, and supporting papers), answer concisely."
    )
    assert s.send_message(prompt, view_nodes=view)["success"]
    assert _context_nodes(r) == ["resveratrol", "sirt1"]


def test_allowed_nodes_blocks_off_view_hops_and_papers():
    from types import SimpleNamespace
    from netmedex.graph_rag import GraphRetriever

    g = nx.Graph()
    g.graph["edge_method"] = "semantic"
    for nid, ntype in (
        ("a", "Chemical"),
        ("b", "Gene"),
        ("c", "Disease"),
        ("off1", "Gene"),
        ("off2", "Chemical"),
    ):
        g.add_node(nid, name=nid, type=ntype, pmids=["111"] if not nid.startswith("off") else ["999"])
    g.add_edge(
        "a", "b",
        pmids=["111"],
        relations={"111": {"activates"}},
        confidences={"111": 0.9},
        edge_weight=1.0,
    )
    g.add_edge(
        "b", "c",
        pmids=["111"],
        relations={"111": {"treats"}},
        confidences={"111": 0.9},
        edge_weight=1.0,
    )
    # Stronger off-view edge that would otherwise be traversed in 1-hop/2-hop
    g.add_edge(
        "b", "off1",
        pmids=["999"],
        relations={"999": {"inhibits"}},
        confidences={"999": 0.99},
        edge_weight=5.0,
    )
    g.add_edge(
        "off1", "off2",
        pmids=["999"],
        relations={"999": {"activates"}},
        confidences={"999": 0.99},
        edge_weight=5.0,
    )

    retriever = GraphRetriever(g)
    ctx_strict, paths_strict = retriever.get_subgraph_context_with_paths(
        ["a", "b", "c"], query="a b c", allowed_nodes={"a", "b", "c"}
    )
    assert paths_strict
    for p in paths_strict:
        assert "off1" not in p["path"] and "off2" not in p["path"]
    assert "off1" not in ctx_strict and "off2" not in ctx_strict

    # Full ChatSession with strict view synthesis must NOT pull off-view paper 999 into RAG
    rag = MagicMock()
    rag.documents = {
        "111": SimpleNamespace(weight=1.0, title="On-view paper", abstract="a activates b and c", study_category="Original Research"),
        "999": SimpleNamespace(weight=9.0, title="Off-view paper", abstract="off1 inhibits off2", study_category="Review"),
    }
    rag.search.return_value = [("999", 0.99), ("111", 0.70)]
    captured = {}

    def _fmt(results, supplement_notes=None):
        chosen = [p for p, _ in results]
        captured["pmids"] = chosen
        return "\n".join(f"PMID: {p}" for p in chosen), chosen

    rag.format_context.side_effect = _fmt
    llm = MagicMock()
    llm.provider = "openai"
    llm.model = "gpt-4o-mini"
    llm.chat_completion_text.return_value = "Answer [PMID:111]."
    llm.last_completion_finish_reason = "stop"

    session = ChatSession(rag, llm, graph_retriever=retriever, topic="a and c")
    view = {"visible": ["a", "b", "c"], "selected": [], "focused": ["b"]}
    res = session.send_message(
        "Based on the currently displayed curated subnetwork (all visible nodes, directional pathways, bridges, and supporting papers), answer my research question.",
        view_nodes=view,
    )
    assert res["success"] is True
    assert captured["pmids"] == ["111"]
    assert "999" not in captured["pmids"]


def test_view_synthesis_uses_active_spotlight_over_dimmed_visible():
    s, r = _session(find=lambda q: ["apoe"])
    view = {
        "visible": ["resveratrol", "sirt1", "mir-134", "neuroinflammation", "tau"],
        "selected": [],
        "spotlight": ["sirt1", "mir-134"],
        "spotlight_paths": [["sirt1", "mir-134"]],
        "focused": ["resveratrol"],
    }
    prompt = (
        "請根據目前畫面上精選的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），"
        "直接回答我的研究問題。"
    )
    assert s.send_message(prompt, view_nodes=view)["success"]
    assert _context_nodes(r) == ["sirt1", "mir-134"]

    # When spotlight is empty and only stale focused exists, fall back to visible
    view_no_spot = {
        "visible": ["resveratrol", "sirt1", "mir-134", "neuroinflammation"],
        "selected": [],
        "spotlight": [],
        "focused": ["sirt1"],
    }
    assert s.send_message(prompt, view_nodes=view_no_spot)["success"]
    assert _context_nodes(r) == ["resveratrol", "sirt1", "mir-134", "neuroinflammation"]
