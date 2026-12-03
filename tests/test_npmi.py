"""NPMI edge weights: consistent units, co-mention joint counts, low-evidence guards."""

import pytest

from netmedex.graph import NPMI_MIN_SUPPORT, NPMI_SHRINKAGE, PubTatorGraphBuilder
from netmedex.npmi import normalized_pointwise_mutual_information as npmi
from netmedex.pubtator_data import PubTatorAnnotation, PubTatorArticle


def _article(pmid, names):
    text = " ".join(names)
    anns, pos = [], 0
    for name in names:
        anns.append(
            PubTatorAnnotation(
                pmid=pmid, start=pos, end=pos + len(name), name=name,
                identifier_name=None, type="Chemical", mesh=f"D{abs(hash(name)) % 10**6:06d}",
            )
        )
        pos += len(name) + 1
    return PubTatorArticle(
        pmid=pmid, date=None, journal=None, doi=None, title=text, abstract="",
        annotations=anns, relations=[],
    )


def _builder(docs, question=None):
    b = PubTatorGraphBuilder(node_type="all", edge_method="co-occurrence")
    b.add_question_texts(question)
    for i, names in enumerate(docs):
        b.add_article(_article(str(i + 1), names))
    return b


def _edge(g, a, c):
    ids = {d["name"].lower(): n for n, d in g.nodes(data=True)}
    return g.edges[ids[a], ids[c]]


def test_counts_above_n_are_clipped_and_full_cooccurrence_is_one():
    assert npmi(12, 12, 11, 10, 2) == 1.0  # used to be possible with weighted counts
    assert npmi(10, 10, 10, 10, 2) == 1.0


def test_single_cooccurrence_is_not_scored():
    # Two entities seen twice each and together once: 0.74 by chance alone.
    assert npmi(2, 2, 1, 200, 2) > 0.7
    assert npmi(2, 2, 1, 200, 2, support=1, min_support=2) == 0.0


def test_shrinkage_pulls_low_support_toward_zero():
    raw = npmi(2, 2, 2, 200, 2)
    assert npmi(2, 2, 2, 200, 2, shrinkage=1.0) == pytest.approx(raw * 2 / 3)
    big = npmi(40, 40, 40, 200, 2)
    assert npmi(40, 40, 40, 200, 2, shrinkage=1.0) == pytest.approx(big * 40 / 41)


def test_citation_weights_keep_probabilities_in_range():
    # x and y in 45/44 of 50 articles, together in 43: a broad hub pair.
    docs = [["xa", "yb"]] * 43 + [["xa"]] * 2 + [["yb"]] * 1 + [["zz"]] * 4
    plain = _builder(docs)
    g_plain = plain.build(weighting_method="npmi", community=False, with_layout=False)
    weighted = _builder(docs)
    weights = {str(i + 1): 1.3 for i in range(len(docs))}
    g_w = weighted.build(pmid_weights=weights, weighting_method="npmi", community=False, with_layout=False)
    p, w = _edge(g_plain, "xa", "yb")["npmi"], _edge(g_w, "xa", "yb")["npmi"]
    assert w < 0.9  # was forced to 1.0 when N stayed unweighted
    assert w == pytest.approx(p, abs=1e-6)  # uniform weights do not change NPMI


def test_joint_count_is_comention_not_extracted_relations():
    docs = [["aa", "bb"]] * 5 + [["cc"]] * 5
    b = _builder(docs)
    # As if the LLM had found the relation in only 1 of the 5 shared articles.
    for i in range(1, 5):
        b.add_article(_article(f"r{i}", ["aa"]))
    g = b.graph
    e = next(d for u, v, d in g.edges(data=True))
    for pmid in list(e["relations"])[1:]:
        del e["relations"][pmid]
    g = b.build(weighting_method="npmi", community=False, with_layout=False)
    e = _edge(g, "aa", "bb")
    assert e["num_relations"] == 1 and e["num_comention_articles"] == 5
    expected = npmi(9, 5, 5, 14, 2, support=5, min_support=NPMI_MIN_SUPPORT, shrinkage=NPMI_SHRINKAGE)
    assert e["npmi"] == pytest.approx(expected)


def _topic_docs():
    # "topic" is in 40 of 44 articles (91 %), like the searched disease.
    docs = [["topic", "aa"]] * 12 + [["topic", "bb"]] * 3 + [["topic", "cc"]] * 1
    docs += [["topic", "dd", "ee"]] * 6 + [["topic"]] * 18 + [["dd", "ee"]] * 2 + [["zz"]] * 2
    return docs


QUESTION = "How does topic act?"


def test_topic_node_edges_survive_the_default_cutoff():
    g = _builder(_topic_docs(), QUESTION).build(weighting_method="npmi", community=False, with_layout=False)
    aa, bb = _edge(g, "topic", "aa"), _edge(g, "topic", "bb")
    assert aa["npmi_raw"] < 0.1  # NPMI is ~0 against a node in 91 % of articles
    assert aa["npmi"] == pytest.approx(1.0)  # most co-mentioned partner
    assert 0.3 < bb["npmi"] < aa["npmi"]  # ranked by co-mention, log scale
    assert aa["npmi_basis"] == "topic-relative co-mention"
    assert _edge(g, "topic", "cc")["npmi"] == 0.0  # single co-mention: still not scored
    de = _edge(g, "dd", "ee")
    assert "npmi_raw" not in de and de["npmi"] > 0.5  # ordinary pairs keep NPMI
    assert [t["name"].lower() for t in g.graph["npmi_topic_nodes"]] == ["topic"]


def test_frequent_entities_the_question_does_not_name_keep_npmi():
    for question in (None, "How does aa act?"):  # no question / names a rare entity
        g = _builder(_topic_docs(), question).build(weighting_method="npmi", community=False, with_layout=False)
        assert "npmi_raw" not in _edge(g, "topic", "aa")
        assert g.graph["npmi_topic_nodes"] == []


def test_question_entity_in_a_third_of_articles_is_a_topic_node():
    # "drug" in 12 of 36 articles (33 %): NPMI against it is already damped.
    docs = [["drug", "aa"]] * 8 + [["drug", "bb"]] * 4 + [["aa"]] * 4 + [["zz"]] * 20
    g = _builder(docs, "drug and disease").build(weighting_method="npmi", community=False, with_layout=False)
    assert [t["name"].lower() for t in g.graph["npmi_topic_nodes"]] == ["drug"]
    assert _edge(g, "drug", "aa")["npmi"] == pytest.approx(1.0)


def test_query_headers_of_a_pubtator_file_name_the_topic():
    from netmedex.headers import PUBTATOR_QUERY_HEADER, QUERY_HEADER, make_kv_header
    from netmedex.pubtator_data import PubTatorCollection

    b = PubTatorGraphBuilder(node_type="all", edge_method="co-occurrence")
    headers = [make_kv_header(QUERY_HEADER, "主題 topic?"), make_kv_header(PUBTATOR_QUERY_HEADER, '"topic" AND x')]
    articles = [_article(str(i + 1), names) for i, names in enumerate(_topic_docs())]
    b.add_collection(PubTatorCollection(headers=headers, articles=articles), query="raw question")
    assert b.question_texts == ["raw question", "主題 topic?", '"topic" AND x']
    g = b.build(weighting_method="npmi", community=False, with_layout=False, question_texts=["more"])
    assert b.question_texts[-1] == "more"
    assert [t["name"].lower() for t in g.graph["npmi_topic_nodes"]] == ["topic"]


def test_small_corpora_have_no_topic_nodes():
    g = _builder([["topic", "aa"]] * 5 + [["bb"]], QUESTION).build(weighting_method="npmi", community=False, with_layout=False)
    assert g.graph["npmi_topic_nodes"] == []


def test_data_source_names_the_topic_nodes():
    from netmedex.provenance import get_provenance, provenance_rows

    g = _builder(_topic_docs(), QUESTION).build(weighting_method="npmi", community=False, with_layout=False)
    row = dict(provenance_rows(get_provenance(g.graph, g)))["NPMI topic nodes"]
    assert row.startswith("topic (91% of articles)")


def test_one_article_semantic_relation_is_scored_but_co_mention_is_not():
    """A relation stated in one article is evidence; a single co-mention is not.
    Semantic graphs are mostly one-article relations, and the minimum zeroed
    them (12 nodes left under the NPMI view's 0.3 cutoff)."""
    docs = [["aa", "bb"]] + [["cc"]] * 9
    co = _builder(docs).build(weighting_method="npmi", community=False, with_layout=False)
    assert _edge(co, "aa", "bb")["npmi"] == 0

    b = _builder(docs)
    for _, _, d in b.graph.edges(data=True):
        d["type"] = "semantic"
    sem = b.build(weighting_method="npmi", community=False, with_layout=False)
    score = _edge(sem, "aa", "bb")["npmi"]
    assert 0.3 <= score <= 0.5  # passes the default cutoff, shrunk below 2-article relations
