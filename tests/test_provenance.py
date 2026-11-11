"""Build provenance travels with the graph and is shown/exported for reproduction."""

import networkx as nx

from netmedex.provenance import (
    PROVENANCE_KEY,
    get_provenance,
    provenance_rows,
    provenance_text,
    record_provenance,
)


def _graph():
    g = nx.Graph()
    g.add_edge("a", "b")
    for n in g:
        g.nodes[n].update(type="Gene", _id=f"id_{n}", name=n)
    g.edges["a", "b"].update(_id="e1", relations={"1": {"co-mention"}}, edge_weight=1, edge_width=1)
    g.graph["pmid_title"] = {"1": "t"}
    return g


def _api_build(g):
    return record_provenance(
        g,
        source="api",
        input_type="query",
        user_query="白藜蘆醇 microRNA",
        pubtator_query="resveratrol microRNA",
        ai_search=False,
        query_language="Chinese",
        sort_by="date",
        max_articles=1000,
        full_text=True,
        use_mesh=True,
        fetch_citations=False,
        node_type="all",
        edge_method="semantic",
        semantic_threshold=0.5,
        llm_provider="openai",
        llm_model="gpt-4o-mini",
        llm_used_for="query translation, relation extraction",
        relation_verification=False,
        weighting_method="npmi",
        pubtator_filename=None,
        num_articles=1,
    )


def test_record_is_stored_on_the_graph_without_empty_fields():
    g = _graph()
    rec = _api_build(g)
    assert g.graph[PROVENANCE_KEY] is rec
    assert "pubtator_filename" not in rec
    assert rec["netmedex_version"] and rec["created_at"].endswith("+00:00")


def test_rows_cover_the_settings_needed_to_reproduce_a_search():
    g = _graph()
    _api_build(g)
    rows = dict(provenance_rows(get_provenance(g.graph)))
    assert rows["Sort"] == "Recency"
    assert rows["Full text"] == "Yes"
    assert rows["Edge construction"] == "Semantic Analysis (LLM)"
    assert rows["Weighting"] == "NPMI"
    assert rows["Query"] == "白藜蘆醇 microRNA"
    assert rows["PubTator3 query sent"] == "resveratrol microRNA"
    assert rows["LLM"] == "gpt-4o-mini (openai), used for query translation, relation extraction"
    assert rows["Semantic threshold"] == "0.5"


def test_file_source_has_no_search_only_rows():
    g = _graph()
    record_provenance(g, source="file", pubtator_filename="x.pubtator", edge_method="co-occurrence", weighting_method="freq")
    rows = dict(provenance_rows(get_provenance(g.graph)))
    assert rows["PubTator file"] == "x.pubtator"
    assert "Sort" not in rows and "Semantic threshold" not in rows


def test_legacy_graph_falls_back_to_known_fields():
    g = _graph()
    g.graph.update(edge_method="co-occurrence", weighting_method="freq", query="hypoxia")
    rec = get_provenance(g.graph)
    assert rec["legacy"] is True
    text = provenance_text(rec)
    assert "only partial settings" in text
    assert "Edge construction: Co-occurrence" in text and "Query: hypoxia" in text


def test_exports_carry_the_provenance(tmp_path):
    from netmedex.cytoscape_js import save_as_html
    from netmedex.cytoscape_xgmml import save_as_xgmml

    g = _graph()
    _api_build(g)
    save_as_html(g, tmp_path / "g.html")
    head = (tmp_path / "g.html").read_text(encoding="utf-8")[:2000]
    assert head.startswith("<!DOCTYPE html>\n<!--\nNetMedEx graph provenance")
    assert "Sort: Recency" in head and "Full text: Yes" in head
    save_as_xgmml(g, tmp_path / "g.xgmml")
    xml = (tmp_path / "g.xgmml").read_text(encoding="utf-8")
    assert f'name="{PROVENANCE_KEY}"' in xml and "sort_by" in xml


def _weighted_graph(method):
    from netmedex.graph import PubTatorGraphBuilder

    g = nx.Graph()
    for i, (wnr, npmi) in enumerate([(1, 0.12), (3, 0.4), (7, 0.73), (30, 0.95)]):
        g.add_edge(f"a{i}", f"b{i}", weighted_num_relations=wnr, npmi=npmi)
    PubTatorGraphBuilder.recalculate_edge_weights(g, method)
    del g.graph["weighting_method"]  # as in graphs saved before it was recorded
    return g


def test_legacy_weighting_is_inferred_from_edge_weights():
    from netmedex.provenance import infer_weighting_method

    assert infer_weighting_method(_weighted_graph("freq")) == "freq"
    assert infer_weighting_method(_weighted_graph("npmi")) == "npmi"
    rec = get_provenance(_weighted_graph("npmi").graph, _weighted_graph("npmi"))
    assert dict(provenance_rows(rec))["Weighting"] == "NPMI (inferred from edge weights)"


def test_weighting_is_not_guessed_when_weights_fit_neither():
    from netmedex.provenance import infer_weighting_method

    g = _weighted_graph("freq")
    for *_, d in g.edges(data=True):
        d["edge_weight"] = 99.0
    assert infer_weighting_method(g) is None
    assert "Weighting" not in dict(provenance_rows(get_provenance(g.graph, g)))
