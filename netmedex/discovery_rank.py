"""Rank exploratory two-step routes without modifying the underlying graph."""

import re
from itertools import combinations

from netmedex.path_evidence import PathEvidence
from netmedex.question_focus import (
    _is_community,
    _node_names,
    bridge_edge_cost,
    find_question_anchors,
    is_generic_intermediate,
    question_texts,
)


def _name(graph, node):
    return str(graph.nodes[node].get("name") or node).strip().casefold()


def _groups(graph):
    """Keep distinct IDs for traversal. Prefer the longest explicit question terms."""
    texts = question_texts(graph.graph) or [graph.graph.get("question") or ""]
    anchors = find_question_anchors(graph, texts)
    groups = {}
    for n in sorted(anchors, key=str):
        if _is_community(n) or graph.nodes[n].get("type") == "Species":
            continue
        groups.setdefault(_name(graph, n), []).append(n)
    # Competing aliases for the same span yield one concept. A longer
    # phrase such as "muscle atrophy" takes precedence over its components.
    primary = []
    for text in texts:
        hits = []
        for name, nodes in groups.items():
            terms = {name}
            for node in nodes:
                terms.update(_node_names(graph.nodes[node], node))
            for term in terms:
                for match in re.finditer(
                    rf"(?<![\w-]){re.escape(term)}(?![\w-])", text.casefold()
                ):
                    hits.append((-len(term), term != name, match.start(), match.end(), name))
        occupied = []
        for _, _, start, end, name in sorted(hits):
            if any(start < hi and end > lo for lo, hi in occupied):
                continue
            occupied.append((start, end))
            if name not in primary:
                primary.append(name)
        if primary:
            break
    if len(primary) == 1:
        # Category matches have no literal span (e.g. miRNA family members).
        extra = [name for name in groups if name not in {hit[-1] for hit in hits}]
        if extra:
            return groups, [(primary[0], name) for name in extra[:16]]
    keys = primary or list(groups)
    return groups, list(combinations(keys[:12], 2)) or [(name, None) for name in keys]


def signals(graph, path, info):
    papers = [step["papers"] for step in info["steps"]]
    shared = set.intersection(*papers)
    return {
        "question_hits": len(info["nodes"]) + len(info["titles"]),
        "linked": len(set.union(*papers)),
        "shared": len(shared),
        "separate": all(papers) and not shared,
        "direct": len(path) > 2 and graph.has_edge(path[0], path[-1]),
        "minimum": min(map(len, papers)),
        "quoted": info["quoted"],
        "review_only": info["review_only"],
        "mismatch": info["cross_species_note"],
        "caution": info["caution"],
        "hub": max((graph.degree(n) for n in path[1:-1]), default=0),
    }


def priority(s, association_cost=0):
    """Lexicographic reading order, never a probability of novelty or causality."""
    return (
        s["caution"] or bool(s["mismatch"]),
        s["review_only"],
        -s["quoted"],
        -s["question_hits"],
        association_cost if not s["quoted"] else 0,
        not s["separate"],
        s["direct"],
        -min(5, s["minimum"]),
        s["hub"],
        -min(10, s["linked"]),
    )


def automatic_paths(graph, endpoints=None):
    if endpoints is None:
        groups, pairs = _groups(graph)
    else:
        groups = {_name(graph, n): [n] for n in endpoints}
        pairs = list(combinations(groups, 2))
    evidence = PathEvidence(graph)
    ranked = {}
    neighbour_cache = {}

    def eligible(n):
        return (
            not _is_community(n)
            and graph.nodes[n].get("type") != "Species"
            and not is_generic_intermediate(graph.nodes[n], n)
        )

    def neighbours(n, limit):
        if n not in neighbour_cache:
            neighbour_cache[n] = sorted(
                graph[n], key=lambda k: (-len(graph[n][k].get("relations") or ()), str(k))
            )
        return neighbour_cache[n][:limit]

    for left, right in pairs:
        for a in groups[left]:
            cost = bridge_edge_cost(graph, a)
            for b in neighbours(a, 150) if right is None else graph[a]:
                if not eligible(b) or _name(graph, b) in groups:
                    continue
                ends = groups[right] if right else neighbours(b, 60)
                for c in ends:
                    if not graph.has_edge(b, c) or (right is None and not eligible(c)):
                        continue
                    names = tuple(_name(graph, n) for n in (a, b, c))
                    if len(set(names)) < 3:
                        continue
                    # For two fixed endpoints, keep established co-mention ordering
                    # when there are no directional quotations.
                    base = cost(a, b, graph[a][b]) + cost(b, c, graph[b][c]) if right else 0
                    for path in ((a, b, c), (c, b, a)):
                        info = evidence.describe(path)
                        metrics = signals(graph, path, info)
                        if not metrics["minimum"]:
                            continue
                        key = priority(metrics, base), path[0] != a, str(b), tuple(map(str, path))
                        if names not in ranked or key < ranked[names][0]:
                            ranked[names] = key, path
    result = []
    seen = set()
    triples = set()
    for _, path in sorted(ranked.values(), key=lambda item: item[0]):
        middle = _name(graph, path[1])
        triple = frozenset(_name(graph, n) for n in path)
        if middle in seen or triple in triples:
            continue
        seen.add(middle)
        triples.add(triple)
        result.append(path)
        if len(result) == 5:
            break
    return result
