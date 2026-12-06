"""Tests for Kampo/TCM herbal formula NER and Semantic RE formula node promotion."""

from __future__ import annotations

from netmedex.herbal_ner import find_herbal_formula_annotations, lookup_herbal_formula
from netmedex.pubtator_data import PubTatorArticle
from netmedex.pubtator_graph_data import PubTatorNode
from netmedex.semantic_re import _maybe_promote_formula_node


def test_herbal_ner_detects_nyt_and_unifies_kampo_pinyin_spellings():
    title = (
        "Preventive effect of Ninjin-yoei-to, a Kampo medicine, on amyloid beta1-42-induced "
        "neurodegeneration in the dentate gyrus."
    )
    abstract = (
        "Ninjin-yoei-to (NYT), a Kampo medicine, has ameliorative effects on cognitive "
        "dysfunction in Alzheimer's disease."
    )
    anns, aliases = find_herbal_formula_annotations("34193681", title, abstract)
    assert len(anns) >= 1
    assert all(a.mesh == "HERBAL:NYT" and a.type == "Chemical" for a in anns)
    assert "Ninjin-yoei-to" in aliases["HERBAL:NYT"]
    assert "NYT" in aliases["HERBAL:NYT"]

    # Cross-language spelling unification: Chinese pinyin maps to the exact same canonical ID
    assert lookup_herbal_formula("Renshen Yangrong Tang") == ("HERBAL:NYT", "Ninjin-yoei-to")
    assert lookup_herbal_formula("Tokishakuyakusan") == ("HERBAL:DSS", "Danggui Shaoyao San")
    assert lookup_herbal_formula("Yi-Gan San") == ("HERBAL:YKS", "Yokukansan")


def test_herbal_ner_catches_unlisted_formula_and_skips_generic_phrases():
    title = "Jiannao Yizhi Decoction attenuates tau phosphorylation in mice."
    abstract = (
        "This herbal formula and traditional Chinese medicine approach was compared with "
        "Jiannao Yizhi Decoction (JYD) and Boiogito (BOT), a Kampo medicine."
    )
    anns, aliases = find_herbal_formula_annotations("99999999", title, abstract)
    meshes = {a.mesh for a in anns}
    names = {a.name for a in anns}
    assert "Jiannao Yizhi Decoction" in names
    assert "Boiogito" in names
    assert "HERBAL:JIANNAO_YIZHI_DECOCTION" in meshes
    assert "JYD" in aliases["HERBAL:JIANNAO_YIZHI_DECOCTION"]
    # Generic phrases must never be emitted
    assert not any("herbal formula" in n.lower() for n in names)


def test_semantic_re_promotes_grounded_formula_node_only():
    article = PubTatorArticle(
        pmid="12345678",
        title="Effects of Panax notoginseng saponins on Alzheimer's disease",
        abstract="Panax notoginseng saponins ameliorated cognitive decline in mice.",
        date="2024",
        journal="J Ethnopharmacol",
        doi="",
        annotations=[],
        relations=[],
    )
    nodes = {
        "MESH:D000544_Disease": PubTatorNode(
            mesh="MESH:D000544", type="Disease", name="Alzheimer's disease", pmid="12345678"
        )
    }

    # Grounded extract with cue -> promoted cleanly
    nid = _maybe_promote_formula_node("Panax notoginseng saponins", article, nodes)
    assert nid == "HERBAL:PANAX_NOTOGINSENG_SAPONINS_Chemical"
    assert nid in nodes and nodes[nid].type == "Chemical"

    # Un-grounded hallucinated name -> rejected
    assert _maybe_promote_formula_node("Hallucinated Magic Decoction", article, nodes) is None

    # Generic stopword -> rejected even if in text
    assert _maybe_promote_formula_node("herbal extract", article, nodes) is None


def test_boolean_meta_clause_stripping_and_low_recall_relaxation():
    from webapp.llm import relax_boolean_query, strip_meta_boolean_clauses

    over_constrained = (
        '("Kampo medicine" OR "herbal-derived components") AND '
        '(neurodegeneration OR "neurodegenerative disease" OR dementia) AND "regulatory networks"'
    )
    cleaned = strip_meta_boolean_clauses(over_constrained)
    assert "regulatory networks" not in cleaned
    assert '"Kampo medicine"' in cleaned and "neurodegeneration" in cleaned

    # 3 substantive clauses -> relax drops the 3rd trailing clause
    three_clauses = '"Resveratrol" AND "Alzheimer\'s disease" AND "autophagy"'
    assert relax_boolean_query(three_clauses) == '"Resveratrol" AND "Alzheimer\'s disease"'
    # 2 substantive clauses -> stays untouched
    assert relax_boolean_query('"Resveratrol" AND "Alzheimer\'s disease"') is None
