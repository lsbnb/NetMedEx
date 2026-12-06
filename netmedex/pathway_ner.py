"""Dictionary-based NER for named signaling/metabolic pathways (KEGG + Reactome).

A named pathway (e.g. "PI3K/AKT pathway", "Wnt signaling pathway") is a distinct entity category
from a biological-process outcome (netmedex/phenotype_ner.py) or an individual gene: a paper often
invokes the pathway directly ("activates the PI3K/AKT pathway") without naming every gene in it,
and PubTator3 has no pathway annotation type at all. This module closes that gap the same way
phenotype_ner.py does -- deterministic, LLM-free dictionary lookup against KEGG's reference
pathway list and Reactome's human pathway list, each match grounded in a real canonical ID
(KEGG map ID or Reactome stable ID) so it dedupes and merges like any other PubTator-derived node.

See scripts/build_pathway_terms.py for exactly how the bundled dictionary is built.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from netmedex.pubtator_data import PubTatorAnnotation

_DATA_PATH = Path(__file__).parent / "data" / "pathway_terms.json"
_MAX_NGRAM = 8
_TOKEN_RE = re.compile(r"[A-Za-z0-9αβγδκΑΒΓΔΚ]+(?:[-'/][A-Za-z0-9αβγδκΑΒΓΔΚ]+)*")
_GREEK_FOLD = str.maketrans({
    "α": "a",
    "β": "b",
    "γ": "g",
    "δ": "d",
    "κ": "k",
    "‐": "-",
    "–": "-",
    "—": "-",
})


def _norm_pathway_key(text: str) -> str:
    low = text.lower().replace("α", "alpha").replace("β", "beta").replace("γ", "gamma").replace("δ", "delta").replace("κ", "kappa")
    return low.replace("‐", "-").replace("–", "-").replace("—", "-").strip()


# High-signal biomedical pathway & signaling axis aliases commonly written in abstracts
# without the exact KEGG/Reactome full title.
_BIOMEDICAL_PATHWAY_ALIASES: dict[str, tuple[str, str, str]] = {
    **{k: ("R-HSA-9755511", "Nrf2/HO-1 signaling pathway", "Pathway") for k in (
        "nrf2/ho-1", "nrf2-ho-1", "nrf2/ho-1 pathway", "nrf2/ho-1 signaling",
        "nrf2/ho-1 signaling pathway", "nrf2/ho-1 axis", "keap1/nrf2", "keap1-nrf2",
        "keap1/nrf2 pathway", "keap1/nrf2 signaling", "keap1/nrf2/ho-1",
        "keap1-nrf2-ho-1", "nrf2 signaling", "nrf2 signaling pathway",
        "nrf2 pathway", "nrf2/are", "nrf2/are pathway",
    )},
    **{k: ("map04151", "PI3K-Akt signaling pathway", "Pathway") for k in (
        "pi3k/akt", "pi3k-akt", "pi3k/akt/mtor", "pi3k-akt-mtor",
        "pi3k/akt/gsk-3beta", "pi3k/akt/gsk3beta", "pi3k/akt/gsk-3b",
        "pi3k/akt/nrf2", "pi3k/akt/creb", "pi3k/akt/foxo",
        "pi3k/akt signaling", "pi3k-akt signaling", "pi3k/akt axis",
    )},
    **{k: ("map04064", "NF-kappa B signaling pathway", "Pathway") for k in (
        "nf-kb pathway", "nf-kb signaling", "nf-kb signaling pathway",
        "nf-kappab pathway", "nf-kappab signaling", "nf-kappab signaling pathway",
        "tlr4/nf-kb", "tlr4/nf-kappab", "tlr4/myd88/nf-kb", "tlr4/myd88/nf-kappab",
        "ikk/nf-kb",
    )},
    **{k: ("map04010", "MAPK signaling pathway", "Pathway") for k in (
        "mapk/erk", "mapk-erk", "erk/mapk", "ras/raf/mek/erk", "raf/mek/erk",
        "mek/erk", "p38/mapk", "p38 mapk pathway", "p38 mapk signaling",
        "mapk signaling", "mapk pathway", "jnk signaling", "jnk pathway",
        "erk1/2 signaling", "erk1/2 pathway",
    )},
    **{k: ("map04152", "AMPK signaling pathway", "Pathway") for k in (
        "ampk/mtor", "ampk-mtor", "ampk/mtor pathway", "ampk/mtor signaling",
        "ampk/mtor signaling pathway", "ampk/sirt1", "sirt1/ampk",
        "ampk/pgc-1alpha", "ampk signaling", "ampk pathway",
    )},
    **{k: ("map04150", "mTOR signaling pathway", "Pathway") for k in (
        "mtor signaling", "mtor pathway", "mtor/autophagy", "akt/mtor",
    )},
    **{k: ("map04310", "Wnt signaling pathway", "Pathway") for k in (
        "wnt/beta-catenin", "wnt/b-catenin", "wnt-beta-catenin",
        "wnt/beta-catenin pathway", "wnt/beta-catenin signaling",
        "wnt/beta-catenin signaling pathway", "wnt signaling", "wnt pathway",
    )},
    **{k: ("map04630", "JAK-STAT signaling pathway", "Pathway") for k in (
        "jak/stat", "jak-stat", "jak/stat pathway", "jak/stat signaling",
        "jak2/stat3", "jak2/stat3 pathway", "jak2/stat3 signaling", "jak/stat3",
    )},
    **{k: ("map04350", "TGF-beta signaling pathway", "Pathway") for k in (
        "tgf-beta/smad", "tgf-b/smad", "tgf-beta signaling",
        "tgf-beta pathway", "smad signaling",
    )},
    **{k: ("map04621", "NOD-like receptor / NLRP3 inflammasome pathway", "Pathway") for k in (
        "nlrp3 inflammasome", "nlrp3 inflammasome pathway",
        "nlrp3 inflammasome signaling", "nlrp3/caspase-1", "txnip/nlrp3",
    )},
    **{k: ("map04137", "Mitophagy (PINK1/Parkin pathway)", "Pathway") for k in (
        "pink1/parkin", "pink1-parkin", "pink1/parkin pathway",
        "pink1/parkin mitophagy", "pink1/parkin signaling",
    )},
    **{k: ("map04722", "Neurotrophin (BDNF/TrkB) signaling pathway", "Pathway") for k in (
        "camp/pka/creb", "pka/creb", "creb/bdnf", "bdnf/trkb",
        "bdnf/trkb pathway", "bdnf/trkb signaling", "trkb/bdnf",
    )},
    **{k: ("map04330", "Notch signaling pathway", "Pathway") for k in (
        "notch signaling", "notch pathway",
    )},
    **{k: ("map04390", "Hippo signaling pathway", "Pathway") for k in (
        "hippo/yap", "hippo-yap", "hippo signaling", "hippo pathway", "yap/taz",
    )},
}
# Single-word Reactome sub-pathway labels that are overly generic English words
# (e.g. R-HSA-168298 "Release" is Influenza viral release, but falsely matches
# "cytokine release", "Aβ release", etc. in general abstracts).
_GENERIC_PATHWAY_BLOCKLIST = frozenset({
    "release",
    "budding",
    "translation",
    "digestion",
    "vitamins",
    "xenobiotics",
})


@lru_cache(maxsize=1)
def _load_term_index() -> dict[str, tuple[str, str, str]]:
    merged = dict(_BIOMEDICAL_PATHWAY_ALIASES)
    if _DATA_PATH.exists():
        with _DATA_PATH.open(encoding="utf-8") as handle:
            raw = json.load(handle)
        for k, v in raw.items():
            if k not in _GENERIC_PATHWAY_BLOCKLIST:
                merged[k] = tuple(v)
    return merged


def find_pathway_annotations(pmid: str, title: str, abstract: str | None) -> list[PubTatorAnnotation]:
    """Scan title+abstract for named-pathway mentions (KEGG/Reactome).

    Returns synthetic PubTatorAnnotation objects (type "Pathway", mesh=the KEGG/Reactome ID) that
    can be fed straight into PubTatorNodeCollection.add_node() alongside the article's real
    PubTator annotations and any phenotype_ner matches.

    Matching is greedy, longest-span-first, non-overlapping, identical in approach to
    phenotype_ner.find_phenotype_annotations. The token pattern additionally allows "/" within a
    token (unlike phenotype_ner) so that compound names like "PI3K/AKT" are scanned as one token
    rather than being split at the slash.
    """
    index = _load_term_index()
    if not index:
        return []

    text = f"{title} {abstract or ''}"
    tokens = list(_TOKEN_RE.finditer(text))
    if not tokens:
        return []

    annotations: list[PubTatorAnnotation] = []
    i = 0
    n = len(tokens)
    while i < n:
        matched = False
        max_span = min(_MAX_NGRAM, n - i)
        for span in range(max_span, 0, -1):
            first, last = tokens[i], tokens[i + span - 1]
            candidate = text[first.start() : last.end()]
            key = _norm_pathway_key(candidate)
            hit = index.get(key)
            if hit:
                ontology_id, canonical_name, entity_type = hit
                annotations.append(
                    PubTatorAnnotation(
                        pmid=pmid,
                        start=first.start(),
                        end=last.end(),
                        name=candidate,
                        identifier_name=canonical_name,
                        type=entity_type,
                        mesh=ontology_id,
                    )
                )
                i += span
                matched = True
                break
        if not matched:
            i += 1

    return annotations
