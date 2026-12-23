"""Question-focused view of a literature network.

A network built from hundreds of articles is too dense to read whole (443 nodes
/ 1,050 edges on the test graph). The Graph tab therefore opens on the part of
it that answers the user's question:

* **anchors** -- entities named in the question (the user's original question,
  the LLM-converted query, or the LLM-inferred query for an uploaded file),
* the **top-k neighbours** of each anchor by evidence strength,

laid out radially with the anchors in the centre. Ranked A-B-C candidates
are kept separately for explicit exploration. The rest of the network stays
available as the base map: Expand / Connect / Search pull nodes from it, and the
user's additions are kept when filters change.

On the test graphs this view has 18-29 nodes instead of ~400.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

import networkx as nx
import numpy as np

from netmedex.layout import resolve_overlaps

TOP_NEIGHBOURS = 5
HUB_PENALTY = 0.25  # per intermediate node, times ln(1 + degree)
NEVER_INTERMEDIATE_TYPES = {"Species"}  # "patient", "mice", "human": not a mechanism
MAX_CATEGORY_ANCHORS = 10  # a generic "microRNA" may match dozens of miRNA nodes
MAX_FOCUS_PATHWAYS = 4
MAX_FOCUS_MECHANISM_HUBS = 6
MIN_NAME_LENGTH = 3

_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+")

GENERIC_SPECIES_NAMES = frozenset({
    "patient", "patients", "human", "humans", "homo sapiens",
    "mouse", "mice", "mus musculus", "rat", "rats", "rattus", "rattus norvegicus",
    "animal", "animals", "mammal", "mammals", "rodent", "rodents", "murine",
    "subject", "subjects", "individual", "individuals", "participant", "participants",
    "control", "controls", "cohort", "cohorts", "volunteer", "volunteers",
    "donor", "donors", "men", "women", "male", "female",
    "adult", "adults", "child", "children", "elderly",
    "sprague-dawley", "wistar", "c57bl/6", "balb/c",
})
_GENERIC_SPECIES_TOKENS = frozenset({
    "patient", "patients", "human", "humans", "mouse", "mice", "rat", "rats",
    "murine", "rodent", "rodents",
})

GENERIC_NODE_NAMES = frozenset({
    # Umbrella diseases/outcomes
    "cancer", "cancers", "tumor", "tumors", "tumour", "tumours",
    "neoplasm", "neoplasms", "malignancy", "malignancies", "carcinoma",
    "disease", "diseases", "disorder", "disorders", "illness",
    "syndrome", "syndromes", "symptom", "symptoms", "condition", "conditions",
    "death", "deaths", "mortality", "survival", "toxicity", "injury",
    "lesion", "lesions", "damage", "dysfunction", "inflammatory", "inflammation",
    # Umbrella biological processes/pathways
    "cellular process", "biological process", "metabolic process",
    "gene expression", "expression", "cell death", "activity", "function",
    "response", "regulation", "synthesis", "metabolism", "binding",
    "signaling", "signalling", "pathway", "pathways", "mechanism", "mechanisms",
    "effect", "effects", "growth", "development",
    # Umbrella chemicals/interventions/herbal meta-terms
    "drug", "drugs", "compound", "compounds", "chemical", "chemicals",
    "agent", "agents", "molecule", "molecules", "substance", "substances",
    "medicine", "medicines", "medication", "medications",
    "treatment", "treatments", "therapy", "therapies",
    "herb", "herbs", "herbal", "herbal medicine", "herbal formula",
    "herbal extract", "plant extract", "chinese medicine",
    "chinese herbal medicine", "traditional chinese medicine",
    "kampo", "kampo medicine", "neuroprotective herb",
    "active ingredient", "active ingredients", "active compound", "active compounds",
    "metabolite", "metabolites", "lipid", "lipids",
    "placebo", "saline", "vehicle", "buffer", "water",
    # Umbrella genes/proteins/cells/tissues
    "gene", "genes", "protein", "proteins", "peptide", "peptides",
    "mrna", "rna", "dna", "cell", "cells", "cancer cell", "cancer cells",
    "tumor cell", "tumor cells", "tissue", "tissues", "organ", "organs",
    "blood", "serum", "plasma", "sample", "samples",
})


def question_texts(graph_attrs: dict) -> list[str]:
    """Question and query texts recorded for the graph (build provenance first)."""
    prov = graph_attrs.get("build_provenance") or {}
    texts = [
        prov.get("user_query"),
        prov.get("pubtator_query"),
        prov.get("inferred_query"),
        *(prov.get("source_queries") or []),
    ]
    texts.append(graph_attrs.get("query"))
    seen, out = set(), []
    for t in texts:
        if t and str(t).strip() and str(t) not in seen:
            seen.add(str(t))
            out.append(str(t))
    return out


def _node_names(data: dict, node) -> list[str]:
    names = [data.get("name") or str(node)]
    aliases = data.get("aliases")
    if isinstance(aliases, str):
        names.append(aliases)
    elif isinstance(aliases, list | set | tuple):
        names.extend(a for a in aliases if a)
    return [str(n).lower().strip() for n in names if n and len(str(n).strip()) >= MIN_NAME_LENGTH]


def _is_community(node) -> bool:
    return str(node).startswith("c") and str(node)[1:].isdigit()


def _article_count(data: dict) -> int:
    count = data.get("num_articles")
    if count is None:
        count = len(data.get("pmids") or [])
    return int(count or 0)


def _singular(name: str) -> str:
    """Crude English singular of the last word, for matching "osteoblasts" in a
    question to an "osteoblast" node and back. Names ending in -ss/-us/-is
    (osteoporosis, virus) are left alone."""
    if len(name) > 4 and name.endswith("ies"):
        return name[:-3] + "y"
    if len(name) > 4 and name.endswith("s") and not name.endswith(("ss", "us", "is")):
        return name[:-1]
    return name


def _normalize_primary_name(data: dict | None, node=None) -> str:
    return " ".join(str((data or {}).get("name") or node or "").lower().split()).strip()


def is_generic_species(data: dict | None, node=None) -> bool:
    """Return True for generic host/model-organism Species nodes (e.g. patients, mice).

    Medicinal plants (Ginkgo biloba, Moringa oleifera) and specific pathogens
    (Helicobacter pylori) return False so they stay eligible as mechanistic entities.
    """
    name = _normalize_primary_name(data, node)
    if not name:
        return False
    if name in GENERIC_SPECIES_NAMES or _singular(name) in GENERIC_SPECIES_NAMES:
        return True
    if str((data or {}).get("type") or "") == "Species":
        tokens = _WORD_TOKEN_RE.findall(name)
        if any(tok in _GENERIC_SPECIES_TOKENS for tok in tokens):
            return True
    return False


def is_generic_node(data: dict | None, node=None) -> bool:
    """Return True for overly generic host or umbrella nodes."""
    name = _normalize_primary_name(data, node)
    if not name:
        return True
    if is_generic_species(data, node):
        return True
    return name in GENERIC_NODE_NAMES or _singular(name) in GENERIC_NODE_NAMES


# Clinical descriptors in data/phenotype_terms.json can dominate co-mention
# paths. Keep them searchable as endpoints and out of query-anchor pruning.
_PATH_DESCRIPTORS = {
    "HP:0032322": "healthy",
    "HP:0040279": "frequency",
    "HP:0012824": "severity",
    "HP:0040285": "excluded",
    "HP:0012830": "position",
    "HP:0003674": "onset",
    "HP:0012823": "clinical modifier",
    "HP:0011008": "temporal pattern",
    "HP:0012831": "laterality",
    "HP:0000005": "mode of inheritance",
    "HP:0031797": "clinical course",
    "HP:0000118": "phenotypic abnormality",
}
_DESCRIPTOR_NAMES = frozenset(_PATH_DESCRIPTORS.values()) | {"age of onset", "intensity", "inheritance"}


def is_generic_intermediate(data: dict, node=None) -> bool:
    """Apply additional HPO exclusions only when a node connects two path steps."""
    if is_generic_node(data, node):
        return True
    if data.get("type") != "Phenotype":
        return False
    return (
        str(node).removesuffix("_Phenotype") in _PATH_DESCRIPTORS
        or str(data.get("mesh")) in _PATH_DESCRIPTORS
        or _normalize_primary_name(data, node) in _DESCRIPTOR_NAMES
    )


# A path step a wet-lab experiment could target. Diseases, biological processes,
# phenotypes, cell lines and cellular components are read as concept-level links:
# specific enough to survive is_generic_intermediate ("oxidative stress",
# "memory impairment"), yet not an entity an experiment can act on.
MECHANISM_TYPES = frozenset({"Gene", "Protein", "Chemical", "Pathway"})


def is_mechanism_node(data: dict | None, node=None) -> bool:
    """Return True for a molecular entity or pathway usable as a mechanistic step."""
    return str((data or {}).get("type") or "") in MECHANISM_TYPES


def concept_intermediates(graph, path, protected=()) -> list:
    """Intermediates of ``path`` that are not mechanistic, question anchors aside.

    Used to rank paths, never to drop them: a concept-level link is still
    evidence, and on sparse graphs it is often the only link there is. Anchors
    named in the question stay first-class, so asking about oxidative stress
    does not demote the paths that run through it.
    """
    protected = set(protected)
    return [
        n
        for n in path[1:-1]
        if n not in protected and not is_mechanism_node(graph.nodes.get(n), n)
    ]


def _norm_tokens(term: str) -> set[str]:
    return {_singular(tok) for tok in _WORD_TOKEN_RE.findall(term.lower())}


def _whole_word(stem: str) -> re.Pattern:
    """Whole-word match of a name in singular or plural form."""
    if stem.endswith("y") and len(stem) > 3:
        forms = rf"(?:{re.escape(stem)}|{re.escape(stem[:-1])}ies)"
    else:
        forms = rf"{re.escape(stem)}(?:s|es)?"
    return re.compile(rf"(?<![\w-]){forms}(?![\w-])")


def find_question_anchors(graph: nx.Graph, texts: list[str] | None = None) -> set:
    """Nodes named in the question.

    Names and aliases must match as whole words: the substring match used for
    the render safety caps also matched "rat" inside "resveratrol" and
    "inflammation" inside "neuroinflammation". A generic category mention
    ("microRNA", "SNP", "lncRNA") adds the category's most-cited nodes, capped
    at MAX_CATEGORY_ANCHORS.
    """
    from netmedex.graph import PubTatorGraphBuilder

    texts = question_texts(graph.graph) if texts is None else texts
    text = " ".join(texts).lower()
    if not text.strip():
        return set()

    literal, substring = set(), set()
    matched_stems: dict = defaultdict(set)
    for node, data in graph.nodes(data=True):
        if _is_community(node):
            continue
        names = _node_names(data, node)
        stems = {_singular(n) for n in names}
        # Cheap prefilter; "therapy" must also pass for "therapies".
        if any(n in text for n in [*names, *(t[:-1] if t.endswith("y") else t for t in stems)]):
            substring.add(node)
            hits = {s for s in stems if _whole_word(s).search(text)}
            if hits:
                literal.add(node)
                matched_stems[node].update(hits)

    # Prune incidental generic Species (e.g., "patients" when disease/drug anchors exist)
    # and subsumed generic anchors (e.g., "cancer" when "liver cancer" is also matched).
    specific_nodes = [n for n in literal if not is_generic_node(graph.nodes[n], n)]
    if specific_nodes:
        specific_token_sets = [
            _norm_tokens(t)
            for n in specific_nodes
            for t in matched_stems.get(n, set())
            if t
        ]
        pruned_literal = set()
        for n in literal:
            data = graph.nodes[n]
            if is_generic_species(data, n):
                continue
            if is_generic_node(data, n):
                stems_n = [t for t in matched_stems.get(n, set()) if t]
                if stems_n and all(
                    any(_norm_tokens(t) < spec_tokens for spec_tokens in specific_token_sets)
                    for t in stems_n
                ):
                    continue
            pruned_literal.add(n)
        literal = pruned_literal

    # Category expansion from the existing matcher, minus its substring hits.
    category = PubTatorGraphBuilder.find_query_anchor_nodes(graph, text) - substring
    # Ties broken by id: set order differs between processes (hash seed), and two
    # workers must open the same view.
    top_category = sorted(category, key=lambda n: (-_article_count(graph.nodes[n]), str(n)))
    return literal | set(top_category[:MAX_CATEGORY_ANCHORS])


def _strength(data: dict) -> float:
    score = data.get("evidence_score")
    if isinstance(score, int | float):
        return float(score)
    weight = data.get("edge_weight")
    return float(weight) if isinstance(weight, int | float) else 0.0


def _specific_strength(graph: nx.Graph, u, v) -> float:
    """Evidence strength mildly dampened by neighbor degree so generic mega-hubs lose ties."""
    return _strength(graph[u][v]) / (1.0 + 0.12 * math.log1p(graph.degree(v)))


def bridge_edge_cost(G, root):
    """Cost of an edge on a path grown from ``root`` (a core node)."""

    def cost(u, v, data):
        # Reject departure only, so an explicitly requested endpoint is reachable.
        if u != root and (
            G.nodes[u].get("type") in NEVER_INTERMEDIATE_TYPES or is_generic_intermediate(G.nodes[u], u)
        ):
            return None
        support = len(data.get("relations") or {}) or 1
        c = 1.0 + 1.0 / support
        for x in (u, v):
            if x == root:
                continue
            c += HUB_PENALTY * math.log1p(G.degree(x))
        return c

    return cost


def ranked_bridges(G, u, v, top_k, exclude=frozenset(), *, evidence=None, orient=False):
    """Rank A–B–C paths consistently for Question focus and Find Bridges."""
    edge_cost = bridge_edge_cost(G, u)
    common_neighbors = (set(G.neighbors(u)) & set(G.neighbors(v))) - {u, v} - exclude
    scored_two_hop: list[tuple[float, str, list]] = []

    for b in common_neighbors:
        if _is_community(b) or G.nodes[b].get("type") in NEVER_INTERMEDIATE_TYPES or is_generic_intermediate(G.nodes[b], b):
            continue
        c1 = edge_cost(u, b, G.edges[u, b])
        c2 = edge_cost(b, v, G.edges[b, v])
        if c1 is None or c2 is None:
            continue
        path = [u, b, v]
        # Automatically inferred pairs have no user-specified start or end.
        if orient and evidence and evidence.key(path[::-1]) < evidence.key(path):
            path.reverse()
        scored_two_hop.append((c1 + c2, str(b), path))

    if scored_two_hop:
        scored_two_hop.sort(key=lambda item: (item[0], item[1]))
        if evidence:
            scored_two_hop.sort(key=lambda item: evidence.key(item[2]))
        return [item[2] for item in scored_two_hop[: max(1, top_k)]]

    return []


def question_bridges(graph, anchors):
    """Reserve more bridges per pair for questions with fewer entities."""
    from netmedex.path_evidence import PathEvidence

    evidence = PathEvidence(graph)
    ordered = sorted(anchors, key=str)
    limit = 5 if len(ordered) == 2 else 3 if len(ordered) <= 4 else 2
    return [
        path
        for i, a in enumerate(ordered)
        for b in ordered[i + 1:]
        for path in ranked_bridges(graph, a, b, limit, exclude=anchors, evidence=evidence, orient=True)
    ]


def focus_node_set(graph: nx.Graph, anchors: set, top_k: int = TOP_NEIGHBOURS, *, bridges=None) -> set:
    """Keep proposed intermediates out of the initial canvas, including hub picks."""
    anchors = {a for a in anchors if a in graph}
    nodes = set(anchors)
    if bridges is None:
        bridges = question_bridges(graph, anchors)
    anchor_list = sorted(anchors, key=str)
    for a in anchor_list:
        specific_nbrs = sorted(
            (
                m
                for m in graph[a]
                if not _is_community(m) and not is_generic_node(graph.nodes[m], m)
            ),
            key=lambda m: (-_specific_strength(graph, a, m), str(m)),
        )
        if specific_nbrs:
            nodes.update(specific_nbrs[:top_k])
        elif top_k >= 1:
            fallback_nbrs = sorted(
                (m for m in graph[a] if not _is_community(m)),
                key=lambda m: (-_strength(graph[a][m]), str(m)),
            )
            if fallback_nbrs:
                nodes.add(fallback_nbrs[0])
    if top_k >= 2 and anchor_list:
        one_hop = set()
        for a in anchor_list:
            one_hop.update(
                m
                for m in graph[a]
                if m not in nodes and not _is_community(m) and not is_generic_node(graph.nodes[m], m)
            )
        pathway_hits = sorted(
            (n for n in one_hop if graph.nodes[n].get("type") == "Pathway"),
            key=lambda n: (
                -int(bool(graph.nodes[n].get("is_shared_core"))),
                -_article_count(graph.nodes[n]),
                -graph.degree(n),
                str(n),
            ),
        )
        nodes.update(pathway_hits[:MAX_FOCUS_PATHWAYS])
        one_hop -= set(pathway_hits[:MAX_FOCUS_PATHWAYS])
        anchor_link_count = {
            n: sum(1 for a in anchor_list if graph.has_edge(a, n))
            for n in one_hop
        }
        hub_hits = sorted(
            (
                n
                for n in one_hop
                if graph.nodes[n].get("type") in {"Gene", "Chemical"}
                and _article_count(graph.nodes[n]) >= 2
            ),
            key=lambda n: (
                -int(bool(graph.nodes[n].get("is_shared_core"))),
                -anchor_link_count[n],
                -_article_count(graph.nodes[n]),
                -min(graph.degree(n), 25),
                str(n),
            ),
        )
        nodes.update(hub_hits[:MAX_FOCUS_MECHANISM_HUBS])
    return nodes - {path[1] for path in bridges}


def _relax_radial_positions(
    graph: nx.Graph,
    pos: dict,
    anchors: list,
    spacing: float,
    iterations: int = 40,
) -> dict:
    """Short-range constrained force relaxation + overlap removal for radial_layout.

    Keeps the concentric ring structure recognizable while allowing connected
    neighbours on the same or adjacent rings to pull closer and separate colliding
    labels, reducing cross-center chords without breaking anchor centrality.
    """
    nodes = sorted(pos, key=str)
    n_cnt = len(nodes)
    if n_cnt < 2 or n_cnt > 300:
        return {n: (float(pos[n][0]), float(pos[n][1])) for n in nodes}

    coords = np.array([[float(pos[n][0]), float(pos[n][1])] for n in nodes], dtype=np.float64)
    r_target = np.hypot(coords[:, 0], coords[:, 1])
    anchor_set = set(anchors)
    is_anchor = np.array([n in anchor_set for n in nodes], dtype=bool)

    undirected = graph.to_undirected(as_view=True) if graph.is_directed() else graph
    adj = nx.to_numpy_array(undirected, nodelist=nodes, weight=None, dtype=np.float64)
    np.fill_diagonal(adj, 0.0)
    adj = np.minimum(adj + adj.T, 1.0)

    degs = np.array([max(1, undirected.degree(n)) for n in nodes], dtype=np.float64)
    ideal_len = 175.0 + 16.0 * np.sqrt(degs[:, None] + degs[None, :])
    k_rep_sq = 195.0 * 195.0

    for it in range(iterations):
        t = 28.0 - (26.0 * it / max(iterations - 1, 1))
        dx = coords[:, 0:1] - coords[None, :, 0]
        dy = coords[:, 1:2] - coords[None, :, 1]
        dist = np.sqrt(dx * dx + dy * dy + 1e-6)
        safe_d = np.maximum(dist, 25.0)

        rep = k_rep_sq / (safe_d * safe_d)
        att = adj * (dist / np.maximum(ideal_len, 1.0))
        force = rep - att
        np.fill_diagonal(force, 0.0)

        disp_x = np.sum((dx / safe_d) * force, axis=1)
        disp_y = np.sum((dy / safe_d) * force, axis=1)
        disp = np.column_stack((disp_x, disp_y))

        step_len = np.hypot(disp[:, 0], disp[:, 1])
        scale_step = np.where(step_len > 1e-6, np.minimum(t, step_len) / np.maximum(step_len, 1e-6), 0.0)
        disp *= scale_step[:, None]

        # Soft radial tether so nodes stay near their hop ring band.
        cur_r = np.hypot(coords[:, 0], coords[:, 1])
        radial_unit = np.where(
            cur_r[:, None] > 1e-6,
            coords / np.maximum(cur_r[:, None], 1e-6),
            np.zeros_like(coords),
        )
        disp += radial_unit * ((r_target - cur_r) * 0.22)[:, None]

        if len(anchors) == 1:
            disp[is_anchor] = 0.0
        coords += disp

    relaxed = resolve_overlaps(
        undirected,
        {n: coords[i] for i, n in enumerate(nodes)},
        min_gap=max(24.0, spacing * 0.14),
        max_iter=30,
    )

    anchor_radii = [math.hypot(float(relaxed[a][0]), float(relaxed[a][1])) for a in anchors if a in relaxed]
    min_outer_r = (max(anchor_radii) if anchor_radii else 0.0) + max(85.0, spacing * 0.45)

    out: dict = {}
    for idx_n, node in enumerate(nodes):
        x, y = float(relaxed[node][0]), float(relaxed[node][1])
        if node not in anchor_set:
            r = math.hypot(x, y)
            if r < min_outer_r:
                theta = math.atan2(y, x) if r > 1e-6 else (2.0 * math.pi * idx_n / n_cnt)
                x = min_outer_r * math.cos(theta)
                y = min_outer_r * math.sin(theta)
        out[node] = (x, y)
    return out


def radial_layout(graph: nx.Graph, anchors: set, spacing: float = 185.0) -> dict:
    """Anchors on the inner ring, other nodes on rings by hop distance from the
    nearest anchor, refined to reduce same-ring crossings and label overlaps.

    ``spacing`` is the minimum arc length between neighbours on a ring; nodes
    are up to 65 px wide plus a wrapped label, so 185 keeps them apart."""
    anchors = [a for a in sorted(anchors, key=str) if a in graph]
    if not anchors:
        return {}
    dist = nx.multi_source_dijkstra_path_length(graph, anchors, weight=lambda u, v, d: 1)
    max_level = max(dist.values(), default=0)
    unreachable = [n for n in graph if n not in dist]
    levels: dict[int, list] = defaultdict(list)
    for node, d in dist.items():
        levels[d].append(node)
    if unreachable:
        levels[max_level + 1] = sorted(unreachable, key=str)

    # Anchor order: greedy chain through anchor-anchor links (fewer crossings).
    order = [max(anchors, key=lambda a: (graph.degree(a), str(a)))]
    remaining = set(anchors) - set(order)
    while remaining:
        last = order[-1]
        nxt = max(remaining, key=lambda a: (graph.has_edge(last, a), graph.degree(a), str(a)))
        order.append(nxt)
        remaining.discard(nxt)

    pos, angle = {}, {}
    radius = 0.0
    for level in sorted(levels):
        ring = order if level == 0 else sorted(levels[level], key=str)
        n = len(ring)
        if level == 0 and n == 1:
            radius = 0.0
        else:
            radius = max(radius + spacing * (1.65 if level else 1.25), n * spacing / (2 * math.pi))
        if level == 0:
            targets = {node: 2 * math.pi * i / n for i, node in enumerate(ring)}
        else:
            targets = {}
            for node in ring:
                inner = [angle[m] for m in graph[node] if m in angle]
                if inner:
                    targets[node] = math.atan2(
                        sum(math.sin(t) for t in inner), sum(math.cos(t) for t in inner)
                    ) % (2 * math.pi)
                else:
                    targets[node] = 0.0
        ordered = sorted(ring, key=lambda m: (targets[m], str(m)))
        # Even spacing in target order, rotated so nodes sit near their targets.
        offset = 0.0
        if level and ordered:
            base = [2 * math.pi * i / n for i in range(n)]
            offset = math.atan2(
                sum(math.sin(targets[m] - b) for m, b in zip(ordered, base, strict=True)),
                sum(math.cos(targets[m] - b) for m, b in zip(ordered, base, strict=True)),
            )
        for i, node in enumerate(ordered):
            theta = (2 * math.pi * i / n + offset) if n > 1 or level else 0.0
            if level == 0 and n == 1:
                theta = 0.0
            angle[node] = theta

        # Same-ring barycenter refinement: pull mutually linked neighbours closer on the ring
        # to reduce cross-center chord crossings before relaxation.
        if level >= 1 and n > 2:
            ring_set = set(ordered)
            for _ in range(2):
                refined = {}
                for node in ordered:
                    inner_t = [angle[m] for m in graph[node] if m in angle and m not in ring_set]
                    same_t = [angle[m] for m in graph[node] if m in ring_set and m != node]
                    sx = sy = 0.0
                    if inner_t:
                        w_in = 0.55 / len(inner_t)
                        sx += sum(math.cos(t) for t in inner_t) * w_in
                        sy += sum(math.sin(t) for t in inner_t) * w_in
                    if same_t:
                        w_sm = (0.45 if inner_t else 1.0) / len(same_t)
                        sx += sum(math.cos(t) for t in same_t) * w_sm
                        sy += sum(math.sin(t) for t in same_t) * w_sm
                    if sx == 0.0 and sy == 0.0:
                        refined[node] = angle[node]
                    else:
                        refined[node] = math.atan2(sy, sx) % (2 * math.pi)
                ordered = sorted(ordered, key=lambda m: (refined[m], str(m)))
                base = [2 * math.pi * i / n for i in range(n)]
                offset = math.atan2(
                    sum(math.sin(refined[m] - b) for m, b in zip(ordered, base, strict=True)),
                    sum(math.cos(refined[m] - b) for m, b in zip(ordered, base, strict=True)),
                )
                for i, node in enumerate(ordered):
                    angle[node] = 2 * math.pi * i / n + offset

        for node in ordered:
            theta = angle[node]
            pos[node] = (radius * math.cos(theta), radius * math.sin(theta))
    return _relax_radial_positions(graph, pos, anchors, spacing)


def apply_question_focus(
    graph: nx.Graph, base_anchors: set, keep_nodes: set | None = None, top_k: int = TOP_NEIGHBOURS
) -> nx.Graph | None:
    """The question subnetwork of an already-filtered ``graph``, with radial
    positions and ``is_anchor`` marks. ``keep_nodes`` (the user's additions)
    are kept if they survived the filters. Returns None when no anchor is in
    the graph, so the caller can fall back to the full view."""
    anchors = {a for a in base_anchors if a in graph}
    if not anchors:
        return None
    bridges = question_bridges(graph, anchors)
    core = focus_node_set(graph, anchors, top_k, bridges=bridges)
    nodes = set(core)
    if keep_nodes:
        nodes |= {n for n in graph if str(n) in keep_nodes}
    # Canonical node/edge order: adjacency order of a rebuilt graph can differ
    # between processes, which changed BFS tie-breaks and so the layout.
    view = graph.subgraph(nodes)
    sub = graph.__class__()
    sub.graph.update(graph.graph)
    sub.add_nodes_from((n, dict(view.nodes[n])) for n in sorted(view.nodes, key=str))
    sub.add_edges_from(
        (u, v, dict(d))
        for u, v, d in sorted(
            ((min(a, b, key=str), max(a, b, key=str), d) for a, b, d in view.edges(data=True)),
            key=lambda e: (str(e[0]), str(e[1])),
        )
    )
    for node, data in sub.nodes(data=True):
        data["is_anchor"] = node in anchors
        # Core = derived from the question; other nodes were added by the user
        # and are the only ones carried over when a filter change rebuilds.
        data["focus_core"] = node in core
        data["parent"] = data.get("parent") if data.get("parent") in sub else None
    sub.graph["view"] = "focus"
    sub.graph["question_bridges"] = bridges
    sub.graph["focus_anchor_count"] = len(anchors)
    nx.set_node_attributes(sub, radial_layout(sub, anchors), "pos")
    return sub
