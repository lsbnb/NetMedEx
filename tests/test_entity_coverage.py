"""Entity coverage: primary cell types, plural question matching, concept merging."""

import networkx as nx

from netmedex.cell_type_ner import find_cell_type_annotations
from netmedex.graph import PubTatorGraphBuilder
from netmedex.pubtator_data import PubTatorAnnotation, PubTatorArticle
from netmedex.question_focus import find_question_anchors


def _cells(text):
    return {(a.name, a.identifier_name, a.mesh) for a in find_cell_type_annotations("1", text, "")}


def test_bone_and_neural_cells_are_annotated():
    found = _cells("Icariin promotes osteoblasts and inhibits osteoclast activity; microglia and astrocytes respond.")
    assert ("osteoblasts", "Osteoblast", "CL:0000062") in found
    assert ("osteoclast", "Osteoclast", "CL:0000092") in found
    assert ("microglia", "Microglial cell", "CL:0000129") in found
    assert ("astrocytes", "Astrocyte", "CL:0000127") in found


def test_gene_and_factor_names_are_not_cells():
    found = _cells("Fibroblast growth factor 2 and platelet-derived growth factor; platelet activating factor.")
    assert not found
    assert _cells("cancer-associated fibroblasts") == {
        ("cancer-associated fibroblasts", "Cancer-associated fibroblast", "CL:0001073")
    }


def _graph(names):
    g = nx.Graph()
    for i, name in enumerate(names):
        g.add_node(f"n{i}", name=name, type="CellLine", num_articles=10 - i)
    return g


def test_question_matches_singular_and_plural_forms():
    g = _graph(["osteoblast", "therapy", "rat", "osteoporosis"])
    anchors = find_question_anchors(g, ["How does icariin regulate osteoblasts and therapies in osteoporosis?"])
    assert anchors == {"n0", "n1", "n3"}  # not "rat" in "regulate"/"resveratrol"
    g = _graph(["osteoblasts"])
    assert find_question_anchors(g, ["one osteoblast"]) == {"n0"}


def _ann(pmid, start, name, type_, mesh):
    return PubTatorAnnotation(pmid=pmid, start=start, end=start + len(name), name=name,
                              identifier_name=None, type=type_, mesh=mesh)


def _article(pmid, with_disease):
    title = "Osteoporosis and IL6 in bone"
    anns = [_ann(pmid, 16, "IL6", "Gene", "3569" if pmid != "3" else "16193")]
    if with_disease:
        anns.append(_ann(pmid, 0, "Osteoporosis", "Disease", "MESH:D010024"))
    else:
        anns.append(_ann(pmid, 0, "Osteoporosis", "Phenotype", "HP:0000939"))
    return PubTatorArticle(pmid=pmid, date=None, journal=None, doi=None, title=title,
                           abstract="", annotations=anns, relations=[])


def _build(**kwargs):
    b = PubTatorGraphBuilder(node_type="all", edge_method="co-occurrence", **kwargs)
    for pmid, disease in (("1", True), ("2", False), ("3", True)):
        b.add_article(_article(pmid, disease))
    return b.build(community=False, with_layout=False)


def _named(g, name):
    return [n for n, d in g.nodes(data=True) if str(d.get("name", "")).lower() == name]


def test_same_name_concepts_are_merged_by_default():
    g = _build()
    (op,) = _named(g, "osteoporosis")
    assert g.nodes[op]["num_articles"] == 3
    assert g.nodes[op]["type"] == "Disease" and op.startswith("MESH:D010024")
    assert g.graph["merge_duplicates"]["scope"] == "concepts"
    # Gene orthologs (human 3569 / mouse 16193) stay apart unless asked.
    assert len(_named(g, "il6")) == 2


def test_concept_merge_can_be_turned_off_and_full_merge_still_works():
    assert len(_named(_build(merge_concepts=False), "osteoporosis")) == 2
    g = _build(merge_duplicates=True)
    assert len(_named(g, "osteoporosis")) == 1 and len(_named(g, "il6")) == 1
    assert g.graph["merge_duplicates"]["scope"] == "all"


def test_drug_names_starting_with_mir_are_not_mirnas():
    """mirtazapine was taken as a miRNA, so "microRNA" questions anchored on it."""
    from netmedex.utils import is_mirna_node

    for name in ("miR-21", "mir21", "microRNA-134", "hsa-mir-4295", "let-7b", "miRNA", "MIR155HG"):
        assert is_mirna_node(name), name
    for name in ("mirtazapine", "mirabegron", "mirror neurons", "miracle"):
        assert not is_mirna_node(name), name


def test_minimal_degree_counts_links_on_screen_until_stable():
    """A single pass left nodes below the threshold once their neighbours were gone."""
    import networkx as nx

    from webapp.callbacks.graph_utils import filter_node

    G = nx.Graph([("a", "b"), ("a", "c"), ("b", "c"), ("c", "d"), ("d", "e"), ("q", "e")])
    filter_node(G, 2, protected_nodes={"q"})
    # e has 2 links only through q; d loses e... every survivor ends with >= 2 links
    assert all(G.degree(n) >= 2 for n in G if n != "q")
    assert "q" in G and set(G) >= {"a", "b", "c"}
    filter_node(G, 1)
    assert "q" in G  # degree 1 means no filtering


def test_core_nodes_include_question_entities_of_a_chinese_question():
    """Connect to Core Nodes found none when the question was in Chinese."""
    from webapp.callbacks.graph_utils import get_anchor_nodes

    g = nx.Graph(query="中草藥對失智的效果？",
                 build_provenance={"pubtator_query": '"Chinese herbal medicine" AND dementia'})
    g.add_node("a", name="chinese herbal medicine", type="Chemical")
    g.add_node("b", name="dementia", type="Disease")
    g.add_node("c", name="curcumin", type="Chemical")
    assert get_anchor_nodes(g) == {"a", "b"}
