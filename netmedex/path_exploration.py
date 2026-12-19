"""Additional hypotheses from retained paths. Never join nodes by name."""

from collections import defaultdict
from functools import lru_cache
from itertools import zip_longest
from math import log1p, sqrt

from netmedex.path_corpus import outside_graph
from netmedex.path_text import _norm
from netmedex.question_focus import is_generic_node

# Typography variants only. Keep ambiguous IDs separate, including orthologs.
_GREEK = str.maketrans({"α": "alpha", "β": "beta", "γ": "gamma", "κ": "kappa", "δ": "delta"})


def _key(value):
    return _norm(str(value).casefold().translate(_GREEK))


def explore(graph, pool, covered, excerpts, article_id, endpoint_candidates=(), supplemental=None):
    """Reserve up to three endpoint picks, then interleave other evidence."""
    titles = graph.graph.get("pmid_title") or {}
    families = defaultdict(set)

    @lru_cache(None)
    def profile(n):
        data = graph.nodes[n]
        kind = data.get("type")
        if kind not in {"Gene", "Protein", "Chemical"} or is_generic_node(data, n):
            return None
        name = _key(data.get("name") or "")
        aliases = data.get("aliases") or ()
        labels = {name} | {
            _key(a)
            for a in ([aliases] if isinstance(aliases, str) else aliases)
            if isinstance(a, str)
        }
        labels = {a for a in labels if len(a.strip()) >= 3 and not a.strip().isdecimal()}
        if not labels:
            return None
        group = (kind, name) if name in labels else (kind, n)
        families[group].add(n)
        return group, labels

    @lru_cache(None)
    def title(k):
        return _key(titles.get(k) or titles.get(str(k)) or "")

    @lru_cache(None)
    def support(anchor, n):
        edge = graph.edges[anchor, n]
        keys = edge.get("relations") or edge.get("pmids") or ()
        papers = set()
        mentions = set()
        for k in keys:
            pid = article_id(k)
            if pid.isdecimal():
                papers.add(pid)
                if any(label in title(k) for label in profile(n)[1]):
                    mentions.add(pid)
        return papers, mentions

    endpoints = defaultdict(lambda: [set(), set()])
    options = []
    for r in pool:
        if r.hops < 2:
            continue
        for side, (anchor, n) in enumerate(((r.path[0], r.path[1]), (r.path[-1], r.path[-2]))):
            if not profile(n):
                continue
            papers, hits = support(anchor, n)
            if not papers:
                continue
            endpoints[n][side].update(papers)
            if n not in covered:
                options.append((r, n, side, papers, hits))

    reserve = outside_graph(graph, supplemental, article_id) if supplemental else {}

    @lru_cache(None)
    def additional(anchor, n):
        return reserve.get(anchor, set()) & reserve.get(n, set())

    replicated = []
    queues = [[], [], []]
    continuation = []
    for i, (route, n, edge, _) in enumerate(endpoint_candidates):
        if n in covered or not profile(n):
            continue
        side = int(edge == -1)
        papers, hits = support(route.path[edge], n)
        if len(papers) >= 2:
            continuation.append(
                (i, route.rank, str(n), route, n, side, "Repeated endpoint support", papers, hits)
            )
    for r, n, side, papers, hits in options:
        group, _ = profile(n)
        peers = families[group] - {n}

        def add(index, score, reason, r=r, n=n, side=side, papers=papers, hits=hits):
            queues[index].append((-score, r.rank, str(n), r, n, side, reason, papers, hits))

        if reserve:
            anchor = r.path[0 if not side else -1]
            new = additional(anchor, n)
            if len(new) >= 2:
                # Normalize by the number of supplemental papers mentioning each entity.
                score = len(new) ** 2 / sqrt(len(reserve[anchor]) * len(reserve[n]))
                if endpoints[n][1 - side] - papers:
                    score *= 2
                if r in excerpts:
                    score *= 1.5
                replicated.append(
                    (
                        -score,
                        r.rank,
                        str(n),
                        r,
                        n,
                        side,
                        "Supplemental endpoint evidence",
                        papers,
                        hits,
                    )
                )
        if r.hops == 2 and not side:
            other, other_hits = support(r.path[-1], n)
            left, right = papers - other, other - papers
            if left and right:
                # Prefer independent publications on both sides to a single shared clique.
                balance = 2 * len(left) * len(right) / (len(left) + len(right))
                add(
                    0,
                    log1p(balance) * (1 + len(hits | other_hits) / len(papers | other)),
                    "Independent endpoint papers",
                )
        if peers:
            opposite = set().union(*(endpoints[p][1 - side] for p in peers))
            if opposite - papers and papers - opposite:
                add(1, log1p(len(papers)) * log1p(len(opposite)), "Same name across endpoints")
            elif len(hits) >= 2:
                add(1, log1p(len(hits)), "Repeated title mentions with ambiguous ID")
        if r in excerpts and hits:
            add(2, len(hits) / len(papers) * log1p(len(hits)), "Title and cross-paper evidence")
    used = set()

    def candidates(queue, limit):
        count = 0
        for _, _, _, r, n, side, reason, papers, hits in sorted(queue, key=lambda x: x[:3]):
            group = profile(n)[0]
            if n in covered or group in used:
                continue
            used.add(group)
            covered.update(r.path[1:-1])
            yield (
                r,
                {
                    "node": n,
                    "reason": reason,
                    "side": "Start" if not side else "End",
                    "papers": sorted(papers),
                    "supplemental": sorted(additional(r.path[0 if not side else -1], n))
                    if reserve
                    else [],
                    "titles": sorted(hits),
                    "other_ids": sorted(map(str, families[group] - {n})),
                    "peer_support": {
                        str(p): sorted(endpoints[p][1 - side])
                        for p in sorted(families[group] - {n}, key=str)
                        if endpoints[p][1 - side]
                    },
                    "opposite": sorted(support(r.path[-1], n)[0])
                    if r.hops == 2 and not side
                    else [],
                },
            )
            count += 1
            if count == limit:
                break

    selected = list(candidates(continuation, 3))
    selected.extend(candidates(replicated, 3))
    yield from selected
    remaining = 6 - len(selected)
    if not remaining:
        return
    for batch in zip_longest(*(candidates(q, 2) for q in queues)):
        for pick in batch:
            if pick:
                yield pick
                remaining -= 1
                if not remaining:
                    return
