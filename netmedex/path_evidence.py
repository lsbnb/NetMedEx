"""Question-aware ranking within one search. Scores never change graph or chat scope."""

from __future__ import annotations

import re
from itertools import pairwise

from netmedex.path_discovery import article_id, directional_events
from netmedex.question_focus import _node_names
from netmedex.relation_types import normalize_relation_type, relation_polarity

_STOP = set(
    """the and with from through via that this are what how can does which when where
why have has for between into their effects effect affect affects role relationship mechanisms
mechanism regulate regulates regulation evidence study studies may could would investigate mediated
influence associated association using not and via pathway pathways related in vitro vivo""".split()
)

TIERS = ("Exploratory association", "Potential mechanism", "Evidence-supported steps")


_SPECIES_TAXON = {
    "9606": "human",
    "10090": "mouse",
    "10116": "rat",
    "7955": "zebrafish",
    "7227": "fly",
    "6239": "worm",
    "9913": "cow",
    "9823": "pig",
    "9615": "dog",
    "9031": "chicken",
    "10029": "hamster",
    "9986": "rabbit",
    "9544": "monkey",
}

_SPECIES_ALIASES = {
    "human": "human",
    "humans": "human",
    "homo sapiens": "human",
    "patient": "human",
    "patients": "human",
    "mouse": "mouse",
    "mice": "mouse",
    "mus musculus": "mouse",
    "murine": "mouse",
    "rat": "rat",
    "rats": "rat",
    "rattus norvegicus": "rat",
    "zebrafish": "zebrafish",
    "danio rerio": "zebrafish",
    "drosophila": "fly",
    "fruit fly": "fly",
    "drosophila melanogaster": "fly",
    "c. elegans": "worm",
    "caenorhabditis elegans": "worm",
    "rabbit": "rabbit",
    "rabbits": "rabbit",
    "oryctolagus cuniculus": "rabbit",
    "pig": "pig",
    "pigs": "pig",
    "porcine": "pig",
    "sus scrofa": "pig",
    "monkey": "monkey",
    "macaque": "monkey",
    "macaca": "monkey",
    "primate": "monkey",
    "dog": "dog",
    "dogs": "dog",
    "canine": "dog",
    "canis familiaris": "dog",
    "cow": "cow",
    "bovine": "cow",
    "bos taurus": "cow",
    "chicken": "chicken",
    "gallus gallus": "chicken",
    "hamster": "hamster",
    "hamsters": "hamster",
    "cricetulus griseus": "hamster",
}

_IGNORED_SPECIES = {"", "unknown", "general", "none", "n/a", "na", "unspecified"}


def _normalize_species_value(item) -> str | None:
    """Normalize a single species entry (dict or str) without inventing missing labels."""
    if isinstance(item, dict):
        taxon = str(item.get("taxon_id") or item.get("taxid") or "").strip()
        if taxon in _SPECIES_TAXON:
            return _SPECIES_TAXON[taxon]
        raw = str(item.get("name") or item.get("species") or "").strip()
    elif isinstance(item, str):
        raw = item.strip()
        if raw in _SPECIES_TAXON:
            return _SPECIES_TAXON[raw]
    else:
        return None
    low = raw.casefold()
    if low in _IGNORED_SPECIES:
        return None
    return _SPECIES_ALIASES.get(low, low)


def _extract_species_set(value) -> set[str]:
    found: set[str] = set()
    if value is None:
        return found
    items = [value] if isinstance(value, (str, dict)) else value
    for item in items:
        label = _normalize_species_value(item)
        if label:
            found.add(label)
    return found


def _is_review_meta(meta: dict) -> bool | None:
    """Return True if review, False if explicitly non-review, or None if unknown."""
    if not isinstance(meta, dict):
        return None
    if meta.get("is_review") is True:
        return True
    cat = str(meta.get("study_category") or "").strip().casefold()
    if cat == "review":
        return True
    st = str(meta.get("study_type") or "").strip().casefold()
    if "review" in st:
        return True
    if meta.get("is_review") is False or cat:
        return False
    if st and st not in _IGNORED_SPECIES:
        return False
    return None


def _terms(text):
    return {
        t
        for t in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", str(text).casefold())
        if len(t) >= 3 and not t.isdecimal() and t not in _STOP
    }


class PathEvidence:
    """Cache repeated node, title and edge lookups for the duration of a search."""

    def __init__(self, graph):
        self.graph = graph
        meta = graph.graph
        original = (meta.get("build_provenance") or {}).get("user_query")
        self.terms = _terms(
            str(original or "").strip() or meta.get("question") or meta.get("query") or ""
        )
        self.titles = meta.get("pmid_title") or {}
        self.pmid_metadata = meta.get("pmid_metadata") or {}
        self.nodes = {}
        self.matches = {}
        self.steps = {}

    def node_terms(self, node):
        if node not in self.nodes:
            names = _node_names(self.graph.nodes[node], node)
            self.nodes[node] = self.terms & _terms(" ".join(names))
        return self.nodes[node]

    def _step_species(self, u, v, edge, papers: set[str]) -> set[str]:
        found = _extract_species_set(edge.get("species"))
        edge_by_pmid = edge.get("study_species_by_pmid") or {}
        if isinstance(edge_by_pmid, dict):
            for key, val in edge_by_pmid.items():
                if not papers or article_id(key) in papers:
                    found |= _extract_species_set(val)
        for node in (u, v):
            node_data = self.graph.nodes[node]
            found |= _extract_species_set(node_data.get("species"))
            node_by_pmid = node_data.get("study_species_by_pmid") or {}
            if isinstance(node_by_pmid, dict) and papers:
                for key, val in node_by_pmid.items():
                    if article_id(key) in papers:
                        found |= _extract_species_set(val)
        return found

    def _step_review_only(self, edge, papers: set[str], keys) -> bool:
        tier = str(edge.get("consensus_tier") or "").strip().casefold()
        if tier == "review-only":
            return True
        if tier in {"high consensus", "original study"}:
            return False

        review_papers: set[str] = set()
        original_papers: set[str] = set()
        for key in keys:
            pmid = article_id(key)
            meta = self.pmid_metadata.get(key) or self.pmid_metadata.get(pmid)
            flag = _is_review_meta(meta)
            if flag is True:
                review_papers.add(pmid)
            elif flag is False:
                original_papers.add(pmid)

        # Also inspect mechanism_events study_type when present.
        mech_events = edge.get("mechanism_events") or {}
        if isinstance(mech_events, dict):
            for key, rel_map in mech_events.items():
                pmid = article_id(key)
                if not isinstance(rel_map, dict):
                    continue
                for ev in rel_map.values():
                    flag = _is_review_meta(ev)
                    if flag is True:
                        review_papers.add(pmid)
                    elif flag is False:
                        original_papers.add(pmid)

        if original_papers - review_papers:
            return False
        if not review_papers:
            return False
        return (not papers) or (review_papers >= papers)

    def step(self, u, v):
        if (u, v) not in self.steps:
            edge = self.graph.edges[u, v]
            quotes = {}
            forward, reverse = directional_events(edge, u, v, quotes=quotes)
            ids = edge.get("relations") or edge.get("pmids") or ()
            papers = set()
            terms = {}
            null_results = set()
            rel_pos = set()
            rel_neg = set()
            for key in ids:
                pmid = article_id(key)
                papers.add(pmid)
                if key not in self.matches:
                    title = self.titles.get(key) or self.titles.get(pmid) or ""
                    self.matches[key] = self.terms & _terms(title)
                for term in self.matches[key]:
                    terms.setdefault(term, pmid)
                relations = (edge.get("relations") or {}).get(key) or ()
                if isinstance(relations, str):
                    relations = [relations]
                for r in relations:
                    if not isinstance(r, str):
                        continue
                    if normalize_relation_type(r) == "no_effect":
                        null_results.add(pmid)
                    pol = relation_polarity(r)
                    if pol == "+":
                        rel_pos.add(pmid)
                    elif pol == "-":
                        rel_neg.add(pmid)
            signs = {relation_polarity(r) for r, _ in forward}
            aligned = {p for _, p in forward}
            reverse_pmids = {p for _, p in reverse}
            pos_pmids = {p for r, p in forward if relation_polarity(r) == "+"}
            neg_pmids = {p for r, p in forward if relation_polarity(r) == "-"}

            # Support vs oppose PMID sets (non-overlapping, safe defaults).
            if pos_pmids and neg_pmids:
                major, minor = (
                    (pos_pmids, neg_pmids) if len(pos_pmids) >= len(neg_pmids) else (neg_pmids, pos_pmids)
                )
                support_set = set(major)
                oppose_set = (set(minor) - support_set) | set(null_results) | (reverse_pmids - support_set)
            elif not forward and rel_pos and rel_neg:
                major, minor = (
                    (rel_pos, rel_neg) if len(rel_pos) >= len(rel_neg) else (rel_neg, rel_pos)
                )
                support_set = set(major)
                oppose_set = (set(minor) - support_set) | set(null_results) | (reverse_pmids - support_set)
            else:
                oppose_set = set(null_results) | (reverse_pmids - aligned)
                support_set = (aligned or set(papers)) - oppose_set

            if edge.get("expansion") == "conflict" and not oppose_set:
                added = {article_id(p) for p in (edge.get("added_pmids") or ())}
                if added:
                    oppose_set = added
                    support_set -= added

            species = self._step_species(u, v, edge, papers)
            review_only = self._step_review_only(edge, papers, ids)

            self.steps[u, v] = {
                "papers": papers,
                "terms": terms,
                "quotes": quotes,
                "reverse": reverse,
                "null": null_results,
                "forward": forward,
                "mixed": {"+", "-"} <= signs,
                "aligned": aligned,
                "review_only": review_only,
                "support_pmids": len(support_set),
                "oppose_pmids": len(oppose_set),
                "support_pmid_set": support_set,
                "oppose_pmid_set": oppose_set,
                "species": species,
            }
        return self.steps[u, v]

    def describe(self, path):
        steps = [self.step(u, v) for u, v in pairwise(path)]
        quoted = sum(bool(s["forward"]) for s in steps)
        caution = any(s["mixed"] or s["reverse"] or s["null"] for s in steps)
        tier = 2 if quoted == len(steps) and not caution else int(quoted > 0)
        endpoints = self.node_terms(path[0]) | self.node_terms(path[-1])
        nodes = set().union(*(self.node_terms(n) for n in path[1:-1])) - endpoints
        titles = {}
        for step in steps:
            for term, pmid in step["terms"].items():
                if term not in endpoints and term not in nodes:
                    titles.setdefault(term, pmid)
        common = set.intersection(*(s["aligned"] for s in steps))

        review_only = bool(steps) and all(s["review_only"] for s in steps)
        support_set = set().union(*(s["support_pmid_set"] for s in steps)) if steps else set()
        oppose_set = set().union(*(s["oppose_pmid_set"] for s in steps)) if steps else set()
        species_by_step = [set(s["species"]) for s in steps]
        mismatches = []
        for left, right in pairwise(species_by_step):
            if left and right and left.isdisjoint(right):
                mismatches.append(f"{'/'.join(sorted(left))} → {'/'.join(sorted(right))}")
        cross_species_mismatch = bool(mismatches)
        cross_species_note = (
            f"Cross-species: {'; '.join(mismatches)}" if cross_species_mismatch else ""
        )

        return {
            "steps": steps,
            "tier": tier,
            "quoted": quoted,
            "caution": caution,
            "nodes": sorted(nodes),
            "titles": titles,
            "common": common,
            "review_only": review_only,
            "support_pmids": len(support_set),
            "oppose_pmids": len(oppose_set),
            "species_by_step": species_by_step,
            "cross_species_mismatch": cross_species_mismatch,
            "cross_species_note": cross_species_note,
        }

    def key(self, path):
        """Order by evidence tier, question terms, quote coverage and common papers."""
        info = self.describe(path)
        return (
            -info["tier"],
            -len(info["nodes"]),
            -len(info["titles"]),
            -info["quoted"] / len(info["steps"]),
            info["caution"],
            -int(len(path) > 2 and bool(info["common"])),
        )
