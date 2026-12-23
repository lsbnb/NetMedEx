"""Path ranking. All costs are heuristics within one session graph."""

from __future__ import annotations

import math
from dataclasses import dataclass
from heapq import nsmallest
from itertools import zip_longest

from netmedex.claim_verifier import relation_supported_by_text
from netmedex.npmi import normalized_pointwise_mutual_information
from netmedex.path_exploration import explore
from netmedex.path_text import text_bridges
from netmedex.question_focus import is_generic_node
from netmedex.relation_types import is_directional_relation, normalize_relation_type


class Specificity:
    """Use article sets, never citation weights or numbers of relation mentions."""

    def __init__(self, graph):
        self.docs = {
            n: set(map(article_id, d.get("pmids") or ())) for n, d in graph.nodes(data=True)
        }
        corpus = set(map(article_id, graph.graph.get("pmid_title") or {}))
        corpus.update(map(article_id, graph.graph.get("pmid_metadata") or {}))
        for docs in self.docs.values():
            corpus.update(docs)
        self.size = len(corpus)

    def idf(self, node):
        count = len(self.docs[node])
        if not count or self.size < 2:
            return 0.0
        return math.log((self.size + 1) / (count + 1)) / math.log(self.size + 1)

    def npmi(self, u, v):
        a, b = self.docs[u], self.docs[v]
        joint = len(a & b)
        if joint == self.size:
            return 0.0
        return normalized_pointwise_mutual_information(
            len(a), len(b), joint, self.size, 2, min_support=2, shrinkage=3.0
        )


def article_id(key):
    """Collapse only recognized full-text chunk and abstract suffixes."""
    value = str(key)
    if "_" not in value:
        return value
    number, _, suffix = value.partition("_")
    if number.isdecimal() and (
        suffix == "abs" or (suffix.startswith("c") and suffix[1:].isdecimal())
    ):
        return number
    return value


def directional_events(data, u, v, *, quotes=None):
    """Validate each assertion against its own chunk, endpoints and relation.

    Return forward and reverse events separately. Never borrow a quote or
    direction from another relation, even within the same publication.
    """
    forward, reverse = set(), set()
    endpoints = (str(u), str(v))
    for key, events in (data.get("mechanism_events") or {}).items():
        if not isinstance(events, dict):
            continue
        relations = (data.get("relations") or {}).get(key) or ()
        if isinstance(relations, str):
            relations = (relations,)
        allowed = {normalize_relation_type(r) for r in relations if isinstance(r, str)}
        for label, event in events.items():
            if not isinstance(event, dict) or not isinstance(label, str):
                continue
            relation = normalize_relation_type(label)
            pair = (str(event.get("source_id")), str(event.get("target_id")))
            quote = event.get("evidence")
            if (
                pair in (endpoints, endpoints[::-1])
                and relation in allowed
                and is_directional_relation(relation)
                and event.get("grounding_status") == "directional_quote_aligned"
                and str(event.get("pmid")) == str(key)
                and normalize_relation_type(str(event.get("relation") or "")) == relation
                and isinstance(quote, str)
                and relation_supported_by_text(quote, relation)
            ):
                direction = forward if pair == endpoints else reverse
                direction.add((relation, article_id(key)))
                if quotes is not None:
                    quotes.setdefault((pair == endpoints, relation, article_id(key)), quote)
    return tuple(sorted(forward)), tuple(sorted(reverse))


def aligned_quote(data, u, v, relation):
    return any(r == relation for r, _ in directional_events(data, u, v)[0])


def hub_cost(graph, node, protected, grounded, forward, weight):
    if node in protected:
        return 0.0
    data = graph.nodes[node]
    penalty = weight * math.log1p(graph.degree(node))
    if is_generic_node(data, node):
        return 1.4 + penalty
    if grounded:
        return penalty * 0.1
    if forward and data.get("type") in {"Gene", "Protein", "Pathway"}:
        return penalty * 0.4
    return penalty


@dataclass(frozen=True)
class Route:
    path: tuple
    # Total-hop progress, or (matched Via mask, last boundary depth) pairs.
    state: int | tuple[tuple[int, int], ...] = 0
    cost: float = 0
    neutral: float = 0
    rarity: float = 0
    quotes: int = 0
    all_forward: bool = True

    shared: frozenset = frozenset()

    def extend(self, node, state, base, penalty, rarity, papers, forward):
        return Route(
            self.path + (node,),
            state,
            self.cost + base + penalty,
            self.neutral + base,
            self.rarity + rarity,
            self.quotes + bool(papers),
            self.all_forward and forward,
            papers if not self.hops else self.shared & papers,
        )

    @property
    def hops(self):
        return len(self.path) - 1

    @property
    def rank(self):
        # Average edge quality plus a modest length cost and weakest-link penalty.
        return (
            self.cost / self.hops
            + 0.18 * self.hops
            + 0.45 * (not self.all_forward)
            + 0.3 * (self.quotes < self.hops)
            - 0.35 * bool(self.shared and self.hops > 1)
        )


def strategy_keys(route):
    hops = max(1, route.hops)
    return (
        route.rank if route.hops else 0,
        (not route.shared, -route.quotes / hops, not route.all_forward, route.neutral / hops),
        (-route.rarity / hops, route.cost / hops),
        route.neutral / hops,
    )


def shortlist(routes, limit, progress):
    """Share expansions across balanced, quote-first, rare and hub-neutral queues."""
    if len(routes) <= limit:
        return routes
    keys = [(r, progress(r.state), strategy_keys(r)) for r in routes]
    queues = [nsmallest(limit, keys, key=lambda x: (-x[1], x[2][i])) for i in range(4)]
    picked = {}
    for row in zip(*queues, strict=True):
        for route, _, _ in row:
            picked[route] = None
            if len(picked) == limit:
                return list(picked)
    return list(picked)


def retain_candidates(routes, limit, progress):
    """Reserve representatives for intermediates before filling repeated variants.

    Keep the winners of the existing queues, then use the best ranked route
    through each as-yet uncovered node. Apply only to completed paths.
    """
    if len(routes) <= limit:
        return routes
    ranked = shortlist(routes, limit, progress)
    if limit <= 4 or routes[0].hops < 2:
        return ranked
    chosen = dict.fromkeys(ranked[:4])
    covered = {n for r in chosen for n in r.path[1:-1]}
    for route in sorted(routes, key=lambda r: r.rank):
        if any(n not in covered for n in route.path[1:-1]):
            chosen[route] = None
            covered.update(route.path[1:-1])
            if len(chosen) == limit:
                break
    for route in ranked:
        if len(chosen) == limit:
            break
        chosen[route] = None
    return list(chosen)


def molecular_bridges(graph, routes):
    """Diversify large co-mention result sets with cross-paper molecular paths.

    Yield one candidate per hop length. Require separate publication support
    on the outer edges and a connected evidence trail for every step.
    """
    seen = set()
    for route in routes:
        if route.hops < 2 or route.hops in seen:
            continue
        if not all(
            graph.nodes[n].get("type") in {"Gene", "Protein", "Chemical", "Pathway"}
            and not is_generic_node(graph.nodes[n], n)
            for n in route.path[1:-1]
        ):
            continue
        papers = []
        for u, v in zip(route.path[:-1], route.path[1:], strict=True):
            edge = graph.edges[u, v]
            papers.append(
                {article_id(p) for p in edge.get("relations") or edge.get("pmids") or () if p}
            )
        if all(papers) and papers[0].isdisjoint(papers[-1]):
            seen.add(route.hops)
            yield route


def endpoint_candidates(graph, pool):
    """Interleave start- and end-supported molecules in a ranked co-mention pool.

    Count unique articles per edge. Prefer support concentrated around the
    endpoint over ubiquitous mentions. Use the best complete route for a pair,
    including the cost of any weak or generic steps at the opposite end.
    """
    queues = []
    for endpoint, adjacent in ((0, 1), (-1, -2)):
        best = {}
        for route in pool:
            if route.hops < 2:
                continue
            pair = route.path[endpoint], route.path[adjacent]
            best.setdefault(pair, route)
        ranked = []
        for (anchor, node), route in best.items():
            data = graph.nodes[node]
            if data.get("type") not in {"Gene", "Protein", "Chemical"} or is_generic_node(
                data, node
            ):
                continue
            edge = graph.edges[anchor, node]
            papers = {article_id(k) for k in edge.get("relations") or edge.get("pmids") or () if k}
            if len(papers) < 2:
                continue
            docs = papers | {article_id(k) for k in data.get("pmids") or () if k}
            concentration = len(papers) / len(docs)
            score = math.log1p(len(papers)) * math.sqrt(concentration)
            ranked.append((score, route, node, endpoint, len(papers)))
        ranked.sort(key=lambda item: (-item[0], item[1].rank, str(item[2])))
        queues.append(ranked)
    for pair in zip_longest(*queues):
        for item in pair:
            if item is not None:
                yield item[1:]


def select_paths(
    routes,
    top_k,
    multi,
    *,
    bridge_graph=None,
    suggestions=None,
    text_evidence=True,
    exploration=None,
    suggestion_limit=10,
    evidence_key=None,
    supplemental=None,
):
    """Use explicit evidence order when requested, otherwise diversify strategy winners."""
    if exploration is not None:
        exploration.clear()
        if suggestions is None:
            suggestions = []
    if not routes or top_k < 1:
        return []
    pool = sorted(routes, key=lambda r: r.rank)
    chosen = []
    reasons = {}
    bridges = []
    eligible = (
        bridge_graph is not None
        and top_k >= 10
        and bridge_graph.graph.get("edge_method") == "co-occurrence"
        and not any(r.quotes or r.all_forward for r in pool)
    )
    if eligible and text_evidence:
        bridges = text_bridges(bridge_graph, pool, article_id)
    excerpts = {r: details for _, r, details in bridges}
    candidates = []
    middles = []
    starts = set()

    def pick(route):
        if len(chosen) < top_k and route not in chosen:
            chosen.append(route)
            middles.append(set(route.path[1:-1]))
            starts.add(route.path[0])

    # Preserve the balanced order as the final tie-breaker. Rank before
    # truncation so a question match outside the old top ten can surface.
    if evidence_key is not None:
        chosen = sorted(pool, key=lambda r: evidence_key(r.path))[:top_k]
    elif len(pool) <= top_k:
        chosen = pool
    elif top_k == 1:
        chosen = pool[:1]
    else:
        pick(pool[0])
        # Reserve up to a third of the display for fully grounded, same-paper chains.
        for r in pool:
            if len(chosen) >= max(1, top_k // 3):
                break
            if r.shared and r.hops > 1:
                pick(r)
        deepest = max(r.hops for r in pool)
        if deepest >= 3:
            pick(next(r for r in pool if r.hops == deepest))
        for i in (1, 2, 3):
            pick(min(pool, key=lambda r: strategy_keys(r)[i]))

        # Keep the leading results and evidence quotas. Only supplement an
        # entirely undirected balanced search, never displace quoted chains.
        if (
            bridge_graph is not None
            and top_k >= 5
            and not any(r.quotes or r.all_forward for r in pool)
        ):
            added = 0
            for route in molecular_bridges(bridge_graph, pool):
                if len(chosen) >= top_k - 1:
                    break
                pick(route)
                added += 1
                if added == min(2, top_k // 5):
                    break

            if bridge_graph.graph.get("edge_method") == "co-occurrence" and top_k >= 10:
                candidates = list(endpoint_candidates(bridge_graph, pool))
                # Leave the strongest path and the existing strategy winners intact.
                slots = min(4, top_k - len(chosen))
                covered = {n for r in chosen for n in r.path[1:-1]}
                for route, node, side, count in candidates:
                    if not slots:
                        break
                    if node in covered:
                        continue
                    pick(route)
                    covered.update(route.path[1:-1])
                    reasons[route] = (node, side, count)
                    slots -= 1

    # Update each candidate's maximum Jaccard overlap only for new selections.
    if len(chosen) < top_k and len(chosen) < len(pool):
        pending = {r: set(r.path[1:-1]) for r in pool if r not in chosen}
        similarity = dict.fromkeys(pending, 0.0)
        processed = 0
        while pending and len(chosen) < top_k:
            for other in middles[processed:]:
                for r, nodes in pending.items():
                    common = len(nodes & other)
                    if common:
                        similarity[r] = max(
                            similarity[r], common / (len(nodes) + len(other) - common)
                        )
            processed = len(middles)
            winner = min(
                pending,
                key=lambda r: r.rank
                + 1.5 * similarity[r]
                + (0.75 if multi and r.path[0] in starts else 0),
            )
            pick(winner)
            del pending[winner]
    if suggestions is not None and (candidates or bridges):
        covered = {n for r in chosen for n in r.path[1:-1]}
        for route, node, side, count in candidates:
            if node in covered:
                continue
            reasons[route] = (node, side, count)
            suggestions.append(_result(route, reasons, excerpts))
            covered.update(route.path[1:-1])
            if len(suggestions) >= suggestion_limit:
                break
        for _, route, _ in bridges:
            if len(suggestions) >= suggestion_limit:
                break
            if any(n not in covered for n in route.path[1:-1]):
                suggestions.append(_result(route, reasons, excerpts))
                covered.update(route.path[1:-1])
    if exploration is not None and eligible and len(pool) > top_k:
        covered = {n for r in chosen for n in r.path[1:-1]}
        covered.update(n for item in suggestions for n in item["path"][1:-1])
        for route, detail in explore(
            bridge_graph, pool, covered, excerpts, article_id, candidates, supplemental
        ):
            exploration.append({**_result(route, reasons, excerpts), "exploration": detail})
    if evidence_key is None:
        chosen.sort(key=lambda r: r.rank)
    return [_result(r, reasons, excerpts) for r in chosen]


def _result(r, reasons, excerpts):
    item = {
        "path": list(r.path),
        "cost": r.cost,
        "all_forward": r.all_forward,
        "hop_count": r.hops,
        "quoted_hops": r.quotes,
        "shared_pmids": sorted(r.shared),
        "rank_cost": r.rank,
    }
    if r in excerpts:
        item["text_support"] = excerpts[r]
    if r in reasons:
        node, side, count = reasons[r]
        item["endpoint_support"] = {
            "node": node,
            "side": "Start" if side == 0 else "End",
            "papers": count,
        }
    return item
