"""All-PubMed co-mention counts for selected-path endpoints (netmedex/pubtator_global.py)."""

import networkx as nx
import pytest

from netmedex import pubtator_global as pg
from netmedex.chat import ChatSession
from netmedex.graph_rag import GraphRetriever

API = pg.API


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.delenv("NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE", raising=False)
    pg._accession_cache.clear()
    pg._pair_cache.clear()


def _graph():
    g = nx.Graph()
    g.add_node("MESH:D017255_Chemical", name="acitretin", type="Chemical", mesh="MESH:D017255")
    g.add_node("102_Gene", name="adam 10", type="Gene", mesh="102")
    g.add_node("406901_Gene", name="mir-107", type="Gene", mesh="406901")
    for u, v, pmid in (("MESH:D017255_Chemical", "102_Gene", "1"), ("102_Gene", "406901_Gene", "2")):
        g.add_edge(u, v, relations={pmid: {"associated_with"}},
                   evidences={pmid: {"associated_with": f"Quote {pmid}."}},
                   confidences={pmid: {"associated_with": 0.9}})
    return g


def _mock(requests_mock, co=12, rel=3):
    requests_mock.get(f"{API}/entity/autocomplete/?query=acitretin", json=[
        {"_id": "@CHEMICAL_Other", "db_id": "D999999"},
        {"_id": "@CHEMICAL_Acitretin", "db_id": "D017255"}])
    requests_mock.get(f"{API}/entity/autocomplete/?query=mir-107", json=[
        {"_id": "@GENE_MIR107", "db_id": "406901"}])

    def search(request, context):
        text = request.qs["text"][0].lower()
        return {"count": rel if text.startswith("relations") else co}

    requests_mock.get(f"{API}/search/", json=search)


def test_accession_requires_matching_concept_id(requests_mock):
    _mock(requests_mock)
    g = _graph()
    assert pg.accession_for("MESH:D017255_Chemical", g.nodes["MESH:D017255_Chemical"]) == "@CHEMICAL_Acitretin"
    requests_mock.get(f"{API}/entity/autocomplete/?query=adam 10", json=[{"_id": "@GENE_X", "db_id": "999"}])
    assert pg.accession_for("102_Gene", g.nodes["102_Gene"]) is None


def test_endpoint_counts_and_cache(requests_mock):
    _mock(requests_mock, co=12, rel=3)
    g = _graph()
    pair = ("MESH:D017255_Chemical", "406901_Gene")
    assert pg.endpoint_counts(g, [pair]) == {pair: {"co_mentions": 12, "relations": 3}}
    calls = requests_mock.call_count
    pg.endpoint_counts(g, [pair])
    assert requests_mock.call_count == calls  # cached


def test_failures_and_disable_return_nothing(requests_mock, monkeypatch):
    requests_mock.get(f"{API}/entity/autocomplete/", status_code=500)
    g = _graph()
    assert pg.endpoint_counts(g, [("MESH:D017255_Chemical", "406901_Gene")]) == {}
    monkeypatch.setenv("NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE", "1")
    assert pg.endpoint_counts(g, [("MESH:D017255_Chemical", "406901_Gene")]) == {}


@pytest.mark.parametrize(("co", "expected"), [
    (12, "acitretin and mir-107 appear together in 12 papers (3 with an extracted relation), so this is a known pairing"),
    (0, "acitretin and mir-107 are never mentioned together (an unexplored pair)"),
])
def test_block_reports_endpoint_counts(requests_mock, co, expected):
    _mock(requests_mock, co=co, rel=3)
    g = _graph()
    session = ChatSession(None, None, graph_retriever=GraphRetriever(g), topic="t")
    paths = [{"raw": ["MESH:D017255_Chemical", "102_Gene", "406901_Gene"]}]
    described = session._selected_paths_for_turn({"selected_paths": paths}, True, None, "q")
    block = session.graph_retriever.format_selected_paths_block(described)
    assert expected in block
    assert "6. If a path has an 'Endpoints across all of PubMed' line" in block


def test_directly_linked_endpoints_and_single_hops_are_not_looked_up(requests_mock):
    _mock(requests_mock)
    g = _graph()
    g.add_edge("MESH:D017255_Chemical", "406901_Gene")
    session = ChatSession(None, None, graph_retriever=GraphRetriever(g), topic="t")
    paths = [{"raw": ["MESH:D017255_Chemical", "102_Gene", "406901_Gene"]}, {"raw": ["102_Gene", "406901_Gene"]}]
    described = session._selected_paths_for_turn({"selected_paths": paths}, True, None, "q")
    assert requests_mock.call_count == 0
    assert all("global_endpoints" not in p for p in described)
