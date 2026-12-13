"""A node skipped by _add_nodes (numeric-only name) must not be created bare by edges."""
from __future__ import annotations

from netmedex.graph import PubTatorGraphBuilder
from netmedex.pubtator_data import PubTatorAnnotation, PubTatorArticle, PubTatorCollection


def _ann(pmid, name, type_, mesh):
    return PubTatorAnnotation(pmid=pmid, start=0, end=len(name), name=name,
                              identifier_name=None, type=type_, mesh=mesh)


def _art(pmid, anns):
    return PubTatorArticle(pmid=pmid, date="2025-01-01", journal=None, doi=None,
                           title="t", abstract="a", annotations=anns, relations=[])


def test_numeric_name_node_does_not_become_bare_then_crash():
    coll = PubTatorCollection(articles=[
        # cell line "293" is skipped as a numeric-only name
        _art("1", [_ann("1", "293", "CellLine", "CVCL:0045"),
                   _ann("1", "TP53", "Gene", "7157")]),
        # same identifier later appears with a proper name
        _art("2", [_ann("2", "HEK293", "CellLine", "CVCL:0045"),
                   _ann("2", "TP53", "Gene", "7157")]),
    ], headers=[])
    builder = PubTatorGraphBuilder(node_type="all", edge_method="co-occurrence")
    builder.add_collection(coll)  # used to raise KeyError: 'pmids'
    g = builder.graph
    for _, data in g.nodes(data=True):
        assert "pmids" in data
    cell = [n for n, d in g.nodes(data=True) if d.get("type") == "CellLine"]
    assert cell and g.nodes[cell[0]]["pmids"] == {"2"}
