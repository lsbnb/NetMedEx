"""Deterministic endpoint-only candidate selection for temporal replay."""

from collections import Counter
from math import log1p, prod, sqrt


def rerank(paths, limit=10):
    freq = Counter(n for p in paths for n in p["chain"][1:-1])
    covered = set()
    remaining = dict(enumerate(paths))
    selected = []

    def score(i):
        p = paths[i]
        mids = p["chain"][1:-1]
        support = [len(s["pmids"]) for s in p["steps"]]
        evidence = 0.3 * log1p(min(support)) + 0.15 * log1p(prod(support) ** (1 / len(support)))
        for step in p["steps"]:
            signs = {e["sign"] for e in step["events"] if e["direction"] == "forward"}
            if len(signs) == 1 and all(e["direction"] == "forward" for e in step["events"]):
                evidence += 0.9
        specificity = sum(
            0.25 * n.startswith("@GENE_") - 0.12 * n.startswith("@DISEASE_") for n in mids
        )
        novelty = sum(1 / sqrt(freq[n]) if n not in covered else -1.1 for n in mids)
        return 2 / (1 + i / 8) + evidence + specificity + novelty

    while remaining and len(selected) < limit:
        p = remaining.pop(max(remaining, key=score))
        selected.append(p)
        covered.update(p["chain"][1:-1])
    return selected


def rank_links(graph, names, pool, limit=10):
    """Discount disease shortcuts and repeated guesses, retain off-path witnesses."""
    ranked = []
    for neg, chain, path, gap in pool:
        u, v = next(
            (a, b) for a, b in zip(path, path[1:], strict=False) if (names[a], names[b]) == gap
        )
        bridges = sorted(
            (set(graph[u]) & set(graph[v])) - set(path), key=lambda w: (graph.degree(w), w)
        )
        witnesses = []
        for w in bridges:
            if names[w] in chain or names[w] in witnesses:
                continue
            witnesses.append(names[w])
        if len(witnesses) < 2:
            continue
        weight = (2 if len(chain) == 3 else 1) * (
            0.45 if any(n.startswith("@DISEASE_") for n in chain[1:-1]) else 1
        )
        ranked.append((neg * weight, chain, path, gap, witnesses[:5]))
    selected = {}
    seen = set()
    for _, _, path, gap, witnesses in sorted(ranked):
        if gap in seen:
            continue
        seen.add(gap)
        selected[path] = (gap, witnesses)
        if len(selected) == limit:
            break
    return selected
