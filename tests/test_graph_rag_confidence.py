import networkx as nx

from netmedex.graph_rag import GraphRetriever
from netmedex.chat import ChatSession


def _add_gene(graph, node_id):
    graph.add_node(node_id, name=node_id, type="Gene", pmids=set())


def test_path_ranking_uses_nested_semantic_confidences():
    graph = nx.Graph()
    for node_id in ("A", "high", "low"):
        _add_gene(graph, node_id)
    common = {
        "edge_weight": 1.0,
        "relations": {"1": {"associated_with"}},
        "evidences": {"1": {"associated_with": "supported quote"}},
    }
    graph.add_edge(
        "A",
        "high",
        **common,
        confidences={"1": {"associated_with": 0.95}},
    )
    graph.add_edge(
        "A",
        "low",
        **common,
        confidences={"1": {"associated_with": 0.10}},
    )

    _context, paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["A"], query="A", max_hops=1
    )

    assert paths[0]["names"] == ["A", "high"]
    assert paths[0]["score"] > paths[1]["score"]


def test_score_edge_components_reproduces_final_path_score():
    graph = nx.Graph()
    for node_id in ("A", "high"):
        _add_gene(graph, node_id)
    graph.add_edge(
        "A",
        "high",
        edge_weight=1.0,
        relations={"1": {"associated_with"}},
        evidences={"1": {"associated_with": "supported quote"}},
        confidences={"1": {"associated_with": 0.95}},
    )

    retriever = GraphRetriever(graph)
    _context, paths = retriever.get_subgraph_context_with_paths(["A"], query="A", max_hops=1)

    components = retriever.score_edge_components(
        "A", "high", graph.edges["A", "high"], max_edge_weight=1.0, semantic_relevance_map={}
    )

    # score_edge_components is the single source of truth calculate_score delegates to --
    # recomposing base_score * ontology_multiplier from its raw parts must reproduce the
    # actual path score exactly, and the weighted sum must match the documented 0.3/0.4/0.3 split.
    assert round(components["final_score"], 3) == paths[0]["score"]
    assert components["base_score"] == (
        components["npmi"] * 0.3 + components["calibrated_conf"] * 0.4 + components["rel_score"] * 0.3
    )
    assert components["final_score"] == components["base_score"] * components["ontology_multiplier"]


def test_production_graph_context_includes_pmid_linked_evidence_quote():
    graph = nx.Graph()
    for node_id in ("A", "B"):
        _add_gene(graph, node_id)
    graph.add_edge(
        "A",
        "B",
        edge_weight=1.0,
        relations={"12345": {"activates"}},
        evidences={"12345": {"activates": "A directly activates B after treatment."}},
        confidences={"12345": {"activates": 0.95}},
    )

    context, paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["A"], query="A activates B", max_hops=1
    )

    assert "PMID:12345" in context
    assert "relation=activates" in context
    assert "quote=A directly activates B after treatment." in context
    assert paths[0]["edge_evidence_complete"] == [True]

    class DummyLLM:
        provider = "openai"

    messages = ChatSession(None, DummyLLM())._build_messages(
        "Does A activate B?",
        "PMID: 12345\nAbstract: A directly activates B after treatment.",
        context,
    )
    final_prompt = messages[-1]["content"]
    assert "Knowledge Graph Structure:" in final_prompt
    assert "PMID:12345; relation=activates" in final_prompt
    assert "quote=A directly activates B after treatment." in final_prompt


def test_opposing_polarity_pmids_surface_as_conflict_not_silently_resolved():
    """Two PMIDs reporting opposite direction for the same edge must both reach the
    LLM as a {CONFLICT: ...} marker -- previously _select_edge_support silently kept
    only the higher-confidence side, making the contradiction invisible to Layer 3."""
    graph = nx.Graph()
    for node_id in ("A", "B"):
        _add_gene(graph, node_id)
    graph.add_edge(
        "A",
        "B",
        edge_weight=1.0,
        relations={"111": {"activates"}, "222": {"inhibits"}},
        evidences={
            "111": {"activates": "A activates B in cell line experiments."},
            "222": {"inhibits": "A inhibits B in a separate cohort."},
        },
        confidences={"111": {"activates": 0.9}, "222": {"inhibits": 0.85}},
    )

    context, _paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["A"], query="A and B", max_hops=1
    )

    assert "{CONFLICT:" in context
    assert "PMID:111 activates(+)" in context
    assert "PMID:222 inhibits(-)" in context


def test_agreeing_pmids_do_not_trigger_a_false_conflict():
    """Two PMIDs that agree on direction (or only one PMID) must never produce a
    {CONFLICT: ...} marker -- it should only fire on genuine opposite polarity."""
    graph = nx.Graph()
    for node_id in ("A", "B"):
        _add_gene(graph, node_id)
    graph.add_edge(
        "A",
        "B",
        edge_weight=1.0,
        relations={"111": {"activates"}, "222": {"activates"}},
        evidences={
            "111": {"activates": "A activates B in cell line experiments."},
            "222": {"activates": "A activates B in a separate cohort."},
        },
        confidences={"111": {"activates": 0.9}, "222": {"activates": 0.6}},
    )

    context, _paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["A"], query="A and B", max_hops=1
    )

    assert "{CONFLICT:" not in context


def test_closed_triad_bridge_between_directly_connected_endpoints_is_claim_safe():
    """When A and C are directly connected AND linked via a 2-hop mediator B (A -> B -> C)
    with complete Tier-A directional evidence, querying 'A and C' must promote A -> B -> C
    to Gate Tier A (claim_safe=True) even without explicit 'via' keywords."""
    graph = nx.Graph()
    for node_id in ("Icariin", "miR21", "Osteogenesis"):
        _add_gene(graph, node_id)

    # Direct 1-hop edge between Icariin and Osteogenesis
    graph.add_edge(
        "Icariin",
        "Osteogenesis",
        edge_weight=1.0,
        source_id="Icariin",
        relations={"101": {"promotes"}},
        evidences={"101": {"promotes": "Icariin promotes Osteogenesis in BMSCs."}},
        confidences={"101": {"promotes": 0.92}},
    )
    # 2-hop mediating path: Icariin -> miR21 -> Osteogenesis
    graph.add_edge(
        "Icariin",
        "miR21",
        edge_weight=0.95,
        source_id="Icariin",
        relations={"102": {"upregulates"}},
        evidences={"102": {"upregulates": "Icariin upregulates miR21 expression."}},
        confidences={"102": {"upregulates": 0.94}},
    )
    graph.add_edge(
        "miR21",
        "Osteogenesis",
        edge_weight=0.95,
        source_id="miR21",
        relations={"103": {"promotes"}},
        evidences={"103": {"promotes": "miR21 promotes Osteogenesis differentiation."}},
        confidences={"103": {"promotes": 0.93}},
    )

    _context, paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["Icariin", "Osteogenesis"],
        query="What is the relationship between Icariin and Osteogenesis?",
        max_hops=2,
    )

    triad_paths = [p for p in paths if p["names"] == ["Icariin", "miR21", "Osteogenesis"]]
    assert len(triad_paths) == 1
    assert triad_paths[0]["gate_tier"] == "A"
    assert triad_paths[0]["claim_safe"] is True

