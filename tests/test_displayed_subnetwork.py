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
