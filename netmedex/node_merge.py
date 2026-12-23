"""Merging of nodes that name the same concept under different ids.

Two scopes:
- ``concepts_only`` (on by default, ``PubTatorGraphBuilder(merge_concepts=True)``):
  Disease / Phenotype / BiologicalProcess / Pathway / CellularComponent nodes
  with the same name, plus ad-hoc nodes of that name. These come from
  NetMedEx's own NER adding a GO / HPO / KEGG id next to PubTator's MeSH id
  (e.g. osteoporosis as MeSH D010024 Disease and HPO HP:0000939 Phenotype, each
  in ~half of the evidence).
- everything below (``merge_duplicates=True`` / ``netmedex network
  --merge_duplicates``, off by default): also species orthologs, same-name
  nodes of any other type and gene alias pairs.

PubTator3 gives one concept several identifiers in common cases:
- species orthologs: one NCBI Gene id per species (human IL6 3569, mouse Il6
  16193, rat Il6 24498 ...), so a mixed human/animal corpus splits one gene's
  evidence over several thin edges;
- the same term in different vocabularies: a GO process, a KEGG/Reactome
  pathway, an HPO phenotype and a MeSH disease named alike ("ferroptosis",
  "apoptosis", "hepatocellular carcinoma");
- ad-hoc nodes (no identifier) that duplicate a standard one, often mis-typed;
- one gene under two display names ("il-6" vs "interleukin 6").

Rules: same name and type -> merge; Disease / Phenotype / BiologicalProcess /
Pathway with the same name -> merge; ad-hoc nodes join the standard node of the
same name; genes whose names are *each other's* aliases -> merge pairwise
(one-way aliases are noisy: PubTator maps combined mentions such as "Smad2/3/4"
to several genes). Gene vs chemical stays apart (insulin the gene is not
insulin the drug). The kept node is the best-connected one; merged ids are
recorded in node["merged_ids"] and every name and alias stays an alias, so
search by any of them still finds the node.
"""
from __future__ import annotations

import re
from collections import defaultdict

import networkx as nx

CONCEPT_TYPES = {"Disease", "Phenotype", "BiologicalProcess", "Pathway", "CellularComponent"}
_PER_PMID_FIELDS = ("relations", "confidences", "evidences", "mechanism_events")
_ACRONYM_STOPWORDS = {"of", "the", "and", "in", "for", "to", "with", "by", "on", "at"}
_MIRNA_NUMBER = re.compile(r"(?:mir|microrna|mirna)[-\s]?(\d+[a-z]?)")
_MIRNA_KEY_RE = re.compile(
    r"^(?:(?:hsa|mmu|rno|dme|cel|has)[-_])?"
    r"(?:microrna|mirna|mir)[-\s_]?"
    r"(\d+[a-z]?(?:[-_]\d+)?(?:[~-]\d+[a-z]?)?(?:[-_][35]p|\*|-star)?)$"
)


_CANONICAL_SPELLING_MAP = {
    "nf-kb": "nf-kappab",
    "nfkb": "nf-kappab",
    "nf-kappa b": "nf-kappab",
    "nf-kappab": "nf-kappab",
    "abeta": "amyloid-beta",
    "a-beta": "amyloid-beta",
    "amyloid beta": "amyloid-beta",
    "amyloid-beta": "amyloid-beta",
    "gsk-3b": "gsk-3beta",
    "gsk3b": "gsk-3beta",
    "gsk3beta": "gsk-3beta",
    "gsk-3beta": "gsk-3beta",
    "il-1b": "il-1beta",
    "il1b": "il-1beta",
    "il1beta": "il-1beta",
    "il-1beta": "il-1beta",
    "tnf-a": "tnf-alpha",
    "tnfa": "tnf-alpha",
    "tnfalpha": "tnf-alpha",
    "tnf-alpha": "tnf-alpha",
    "tgf-b": "tgf-beta",
    "tgfb": "tgf-beta",
    "tgfbeta": "tgf-beta",
    "tgf-beta": "tgf-beta",
    "ho1": "ho-1",
    "ho-1": "ho-1",
    "hmox1": "ho-1",
}


def _name(G, n) -> str:
    return str(G.nodes[n].get("name", "")).strip().lower()


def _canonical_key(raw: str) -> str:
    s = (
        str(raw or "")
        .strip()
        .lower()
        .replace("‐", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace("α", "alpha")
        .replace("β", "beta")
        .replace("γ", "gamma")
        .replace("δ", "delta")
        .replace("κ", "kappa")
    )
    s = re.sub(r"\s+", " ", s)
    m_mir = _MIRNA_KEY_RE.match(s)
    if m_mir:
        return f"mir-{m_mir.group(1)}"
    return _CANONICAL_SPELLING_MAP.get(s, s)


def _is_adhoc(G, n) -> bool:
    return str(G.nodes[n].get("mesh") or "-") in ("-", "")


def _keep_rank(G, protected: set[str]):
    # A Phenotype node (HPO id from our own NER) never wins over a same-name
    # node of another type: osteoporosis stays a Disease, keeping its colour
    # and the Disease filter.
    return lambda n: (n in protected, not _is_adhoc(G, n),
                      G.nodes[n].get("type") != "Phenotype", G.degree(n),
                      len(G.nodes[n].get("pmids") or ()), str(n))


def merge_into(G: nx.Graph, keep: str, drop: str, reason: str | None = None) -> None:
    """Fold node `drop` into `keep`: PMIDs, aliases, species context and every
    edge (per-PMID relation / confidence / evidence records are unioned)."""
    kd, dd = G.nodes[keep], G.nodes[drop]
    kd["pmids"] = set(kd.get("pmids") or ()) | set(dd.get("pmids") or ())
    aliases = set(kd.get("aliases") or ()) | set(dd.get("aliases") or ())
    aliases.add(dd.get("name"))
    kd["aliases"] = {a for a in aliases if a}
    species = dict(dd.get("study_species_by_pmid") or {})
    species.update(kd.get("study_species_by_pmid") or {})
    kd["study_species_by_pmid"] = species
    kd["merged_ids"] = sorted(set(kd.get("merged_ids") or ()) | {drop}
                              | set(dd.get("merged_ids") or ()))
    if reason:
        reasons = dict(kd.get("merge_reasons") or {})
        reasons[str(drop)] = reason
        kd["merge_reasons"] = reasons
    if reason == "rule:acronym_full_name" and _is_acronym_of(
        _canonical_key(kd.get("name", "")), _canonical_key(dd.get("name", ""))
    ):
        old_name = kd.get("name")
        if old_name:
            kd["aliases"] = {a for a in (set(kd.get("aliases") or ()) | {old_name}) if a}
        kd["name"] = dd["name"]
    if kd.get("source_sessions") or dd.get("source_sessions"):
        merged_sources = list(
            dict.fromkeys(list(kd.get("source_sessions") or ()) + list(dd.get("source_sessions") or ()))
        )
        kd["source_sessions"] = merged_sources
        kd["is_shared_core"] = len(merged_sources) >= 2
    for _, nb, ed in list(G.edges(drop, data=True)):
        if nb == keep:
            continue
        ed = dict(ed)
        if ed.get("source_id") == drop:
            ed["source_id"] = keep
        if not G.has_edge(keep, nb):
            G.add_edge(keep, nb, **ed)
            continue
        target = G.edges[keep, nb]
        if target.get("source_sessions") or ed.get("source_sessions"):
            merged_edge_sources = list(
                dict.fromkeys(
                    list(target.get("source_sessions") or ()) + list(ed.get("source_sessions") or ())
                )
            )
            target["source_sessions"] = merged_edge_sources
            target["is_shared_core"] = len(merged_edge_sources) >= 2
        for field in _PER_PMID_FIELDS:
            incoming = ed.get(field) or {}
            if not incoming:
                continue
            merged = dict(target.get(field) or {})
            for pmid, value in incoming.items():
                if pmid not in merged:
                    merged[pmid] = value
                elif isinstance(value, set):
                    merged[pmid] = set(merged[pmid]) | value
                elif isinstance(value, dict):
                    merged[pmid] = {**value, **merged[pmid]}
            target[field] = merged
    G.remove_node(drop)


def _name_groups(G, protected, concepts_only: bool = False) -> list[list[str]]:
    rank = _keep_rank(G, protected)
    by_name = defaultdict(list)
    for n in G.nodes:
        key = _canonical_key(_name(G, n))
        if key:
            by_name[key].append(n)
    groups = []
    for key, nodes in by_name.items():
        if len(nodes) < 2:
            continue
        is_mirna = bool(_MIRNA_KEY_RE.match(key))
        standard = [n for n in nodes if not _is_adhoc(G, n)]
        adhoc = [n for n in nodes if _is_adhoc(G, n)]
        buckets = defaultdict(list)
        for n in standard or adhoc:
            t = G.nodes[n].get("type")
            buckets["concept" if t in CONCEPT_TYPES else t].append(n)
        if standard:
            main = max(buckets, key=lambda b: max(rank(n) for n in buckets[b]))
            for n in adhoc:
                t = G.nodes[n].get("type")
                key = "concept" if t in CONCEPT_TYPES and "concept" in buckets else t
                buckets[key if key in buckets else main].append(n)
        groups += [
            sorted(m, key=rank, reverse=True)
            for b, m in buckets.items()
            if len(m) > 1 and (b == "concept" or (b == "Gene" and is_mirna) or not concepts_only)
        ]
    return groups


def _is_acronym_of(short: str, long: str) -> bool:
    s = _canonical_key(short)
    l = _canonical_key(long)
    if not s or not l or len(l) <= len(s) + 2:
        return False
    if not re.fullmatch(r"[a-z0-9]{2,8}", s) or sum(c.isalpha() for c in s) < 2:
        return False
    words = re.findall(r"[a-z0-9]+", l)
    if len(words) < 2:
        return False
    full_initials = "".join(w[0] for w in words)
    no_stop_initials = "".join(w[0] for w in words if w not in _ACRONYM_STOPWORDS)
    return s in (full_initials, no_stop_initials)


def _compatible_concept_pair(G: nx.Graph, a: str, b: str) -> bool:
    ta, tb = G.nodes[a].get("type"), G.nodes[b].get("type")
    if ta == "Gene" or tb == "Gene":
        return False
    if ta == tb:
        return True
    if ta in CONCEPT_TYPES and tb in CONCEPT_TYPES:
        return True
    if _is_adhoc(G, a) and not _is_adhoc(G, b) and tb in CONCEPT_TYPES:
        return True
    if _is_adhoc(G, b) and not _is_adhoc(G, a) and ta in CONCEPT_TYPES:
        return True
    return False


def _concept_acronym_pairs(G: nx.Graph) -> list[tuple[str, str]]:
    """Find verified acronym <-> full-name (or mutual-alias) non-Gene concept pairs."""
    alias_keys = {
        n: {_canonical_key(a) for a in (G.nodes[n].get("aliases") or ()) if a}
        for n in G.nodes
    }
    by_name = defaultdict(list)
    for n in G.nodes:
        if G.nodes[n].get("type") == "Gene":
            continue
        k = _canonical_key(_name(G, n))
        if len(k) >= 2:
            by_name[k].append(n)
    pairs: set[tuple[str, str]] = set()
    for n in G.nodes:
        if G.nodes[n].get("type") == "Gene":
            continue
        na = _canonical_key(_name(G, n))
        if len(na) < 2:
            continue
        for ak in alias_keys[n]:
            if ak == na or ak not in by_name:
                continue
            for m in by_name[ak]:
                if m == n or not _compatible_concept_pair(G, n, m):
                    continue
                nb = ak
                short_n, long_n = (n, m) if len(na) <= len(nb) else (m, n)
                ns, nl = (na, nb) if len(na) <= len(nb) else (nb, na)
                is_acr = _is_acronym_of(ns, nl) and (nl in alias_keys[short_n] or ns in alias_keys[long_n])
                is_mutual = len(ns) >= 3 and nl in alias_keys[short_n] and ns in alias_keys[long_n]
                if is_acr or is_mutual:
                    pairs.add(tuple(sorted((str(n), str(m)))))
    return sorted(pairs)


def _concept_acronym_groups(G: nx.Graph, protected: set[str]) -> list[list[str]]:
    rank = _keep_rank(G, protected)
    pairs = _concept_acronym_pairs(G)
    if not pairs:
        return []
    # Map string IDs back to actual graph node keys (in case nodes are non-str).
    node_by_str = {str(n): n for n in G.nodes}
    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in pairs:
        if a in node_by_str and b in node_by_str:
            adj[a].add(b)
            adj[b].add(a)
    seen: set[str] = set()
    groups: list[list[str]] = []
    for start in sorted(adj):
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            cur = stack.pop()
            comp.append(node_by_str[cur])
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if len(comp) > 1:
            groups.append(sorted(comp, key=rank, reverse=True))
    return groups


def _plausibly_same_gene(x: str, y: str) -> bool:
    mx, my = _MIRNA_NUMBER.search(x), _MIRNA_NUMBER.search(y)
    if mx or my:  # miR-223 vs miR-22-3p are different miRNAs
        return bool(mx and my and mx.group(1) == my.group(1))
    short, long = sorted((x, y), key=len)  # "ppar" (family) vs "pparalpha" (member)
    return not (long.startswith(short) and long[len(short):].strip("-_ ").isalpha())


def _gene_alias_pairs(G, protected) -> list[list[str]]:
    rank = _keep_rank(G, protected)
    genes = [n for n, d in G.nodes(data=True) if d.get("type") == "Gene"]
    aliases = {n: {str(a).lower() for a in (G.nodes[n].get("aliases") or ())} for n in genes}
    owners = defaultdict(set)
    for n in genes:
        for a in aliases[n]:
            if len(a) >= 3:
                owners[a].add(n)
    pairs = set()
    for b in genes:
        nb = _name(G, b)
        if len(nb) < 3:
            continue
        for a in owners.get(nb, ()):
            na = _name(G, a)
            if a != b and na != nb and na in aliases[b] and _plausibly_same_gene(na, nb):
                pairs.add(tuple(sorted((a, b), key=str)))
    used, groups = set(), []
    for a, b in sorted(pairs, key=lambda p: (-max(G.degree(p[0]), G.degree(p[1])), p)):
        if a not in used and b not in used:
            used.update((a, b))
            groups.append(sorted((a, b), key=rank, reverse=True))
    return groups


def find_duplicate_candidates(
    G: nx.Graph, max_pairs: int = 25, include_auto: bool = True
) -> list[dict]:
    """Identify likely unmerged duplicate concepts for diagnostics and manual review.

    Never mutates `G`. Filters out very short noisy aliases (< 3 chars), gene vs
    chemical collisions, and distinct miRNA numbers/strands (e.g. miR-223 vs miR-22-3p).
    When `include_auto=False`, omits unambiguous `rule:mirna_variant` and
    `rule:same_canonical_name` pairs so UI review lists only ambiguous items
    (`rule:species_ortholog`, `rule:shared_alias`).
    """
    rank = _keep_rank(G, set())
    seen: set[tuple[str, str]] = set()
    candidates: list[dict] = []

    def _same_scope(a: str, b: str) -> bool:
        ta, tb = G.nodes[a].get("type"), G.nodes[b].get("type")
        if ta == tb:
            return True
        if ta in CONCEPT_TYPES and tb in CONCEPT_TYPES:
            return True
        return _is_adhoc(G, a) or _is_adhoc(G, b)

    def _add(a: str, b: str, reason: str, priority: int) -> None:
        pair = tuple(sorted((str(a), str(b))))
        if pair in seen or not _same_scope(a, b):
            return
        na, nb = _name(G, a), _name(G, b)
        if len(na) < 3 or len(nb) < 3:
            return
        if G.nodes[a].get("type") == "Gene" and G.nodes[b].get("type") == "Gene":
            if not _plausibly_same_gene(na, nb):
                return
        keep, drop = sorted((a, b), key=rank, reverse=True)
        seen.add(pair)
        candidates.append({
            "keep": str(keep),
            "drop": str(drop),
            "keep_name": str(G.nodes[keep].get("name") or keep),
            "drop_name": str(G.nodes[drop].get("name") or drop),
            "keep_type": str(G.nodes[keep].get("type") or ""),
            "drop_type": str(G.nodes[drop].get("type") or ""),
            "keep_mesh": str(G.nodes[keep].get("mesh") or ""),
            "drop_mesh": str(G.nodes[drop].get("mesh") or ""),
            "reason": reason,
            "_priority": priority,
            "_degree": G.degree(keep) + G.degree(drop),
        })

    # 1. Canonical spelling / miRNA / species ortholog collisions
    by_key = defaultdict(list)
    for n in G.nodes:
        k = _canonical_key(_name(G, n))
        if k:
            by_key[k].append(n)
    for k, nodes in by_key.items():
        if len(nodes) < 2:
            continue
        is_mirna = bool(_MIRNA_KEY_RE.match(k))
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                a, b = nodes[i], nodes[j]
                ta, tb = G.nodes[a].get("type"), G.nodes[b].get("type")
                ma, mb = str(G.nodes[a].get("mesh") or ""), str(G.nodes[b].get("mesh") or "")
                if is_mirna and ta == "Gene" and tb == "Gene":
                    _add(a, b, "rule:mirna_variant", 0)
                elif ta == "Gene" and tb == "Gene" and ma.isdigit() and mb.isdigit() and ma != mb:
                    _add(a, b, "rule:species_ortholog", 1)
                else:
                    _add(a, b, "rule:same_canonical_name", 1)

    # 1b. Verified acronym <-> full-name (or mutual-alias) concept pairs
    node_by_str = {str(n): n for n in G.nodes}
    for a_str, b_str in _concept_acronym_pairs(G):
        if a_str in node_by_str and b_str in node_by_str:
            _add(node_by_str[a_str], node_by_str[b_str], "rule:acronym_full_name", 0)

    # 2. Exact alias == name matches (cross-ontology or spelling synonym)
    alias_owners = defaultdict(set)
    for n, d in G.nodes(data=True):
        for a in (d.get("aliases") or ()):
            ak = _canonical_key(a)
            if len(ak) >= 4:
                alias_owners[ak].add(n)
    for n, d in G.nodes(data=True):
        nk = _canonical_key(d.get("name", ""))
        if len(nk) < 4:
            continue
        for m in alias_owners.get(nk, ()):
            if m != n:
                _add(n, m, "rule:shared_alias", 2)

    candidates.sort(key=lambda c: (c["_priority"], -c["_degree"], c["keep_name"], c["drop_name"]))
    if not include_auto:
        candidates = [
            c for c in candidates
            if c["reason"] not in (
                "rule:mirna_variant", "rule:same_canonical_name", "rule:acronym_full_name"
            )
        ]
    for c in candidates:
        c.pop("_priority", None)
        c.pop("_degree", None)
    return candidates[:max_pairs]


def merge_duplicate_nodes(
    G: nx.Graph, protected: set[str] | None = None, concepts_only: bool = False
) -> dict[str, int]:
    """Merge same-concept nodes in place; returns counts for logging.
    `protected` nodes are always kept when they take part in a merge.
    `concepts_only` limits merging to same-name concept nodes (module docstring)."""
    protected = set(protected or ())
    stats = {"name_groups": 0, "gene_alias_pairs": 0, "nodes_removed": 0}
    steps = [
        ("name_groups", lambda G, p: _name_groups(G, p, concepts_only), "rule:canonical_name"),
        ("name_groups", _concept_acronym_groups, "rule:acronym_full_name"),
    ]
    if not concepts_only:
        steps.append(("gene_alias_pairs", _gene_alias_pairs, "rule:mutual_alias"))
    for key, groups, reason in steps:
        found = groups(G, protected)
        for keep, *drops in found:
            for n in drops:
                merge_into(G, keep, n, reason=reason)
        stats[key] += len(found)
        stats["nodes_removed"] += sum(len(g) - 1 for g in found)
    return stats
