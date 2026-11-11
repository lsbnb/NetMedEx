"""Evidence-strength score for semantic edges (drives the Graph tab's evidence filter).

The LLM's per-relation ``confidence`` alone is a poor filter: models report
0.8-0.97 for almost every relation they emit, and the build step already drops
anything below the semantic threshold (0.4-0.5). On real graphs a confidence
slider therefore hides ~0% of edges up to 0.7 and most of the graph by 0.9, and
it cannot tell an edge reported by 14 papers from one reported by a single
sentence. The score below combines four signals that do separate edges:

* support      -- how many papers report the primary relation (log-scaled,
                  saturating at ``SUPPORT_SATURATION`` papers),
* confidence   -- the LLM confidence of the primary relation, rescaled from the
                  range it actually occupies (0.5-1.0) to 0-1,
* consistency  -- the share of the edge's papers that agree on that relation
                  (edges whose papers disagree score lower),
* specificity  -- a directional/mechanistic relation (inhibits, activates...)
                  scores higher than a bare "associated with".

All four are in [0, 1]; the weighted sum is in [0, 1].
"""

from __future__ import annotations

import bisect
import math
from collections import defaultdict

from netmedex.relation_types import is_directional_relation, normalize_relation_type

SUPPORT_SATURATION = 5  # papers at which the support term reaches 1.0
CONFIDENCE_FLOOR = 0.5  # LLM confidences below this are already dropped at build time
WEIGHTS = {"support": 0.40, "confidence": 0.30, "consistency": 0.15, "specificity": 0.15}
_NON_SPECIFIC = {"associated_with", "co_mention", "co-mention", "co_occurs_with", "related_to", "correlated_with"}


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def edge_evidence_profile(edge_attr: dict) -> dict | None:
    """Return the evidence profile of a semantic edge, or None if it has no
    per-paper confidences (co-occurrence / community edges)."""
    confidences = edge_attr.get("confidences")
    if not isinstance(confidences, dict) or not confidences:
        return None

    per_relation: dict[str, list[float]] = defaultdict(list)
    papers_per_relation: dict[str, set[str]] = defaultdict(set)
    papers: set[str] = set()
    for pmid, rel_map in confidences.items():
        if not isinstance(rel_map, dict):
            continue
        for relation, conf in rel_map.items():
            if not isinstance(conf, int | float):
                continue
            rel = normalize_relation_type(str(relation))
            per_relation[rel].append(float(conf))
            papers_per_relation[rel].add(str(pmid))
            papers.add(str(pmid))
    if not per_relation:
        return None

    # Primary relation: most papers first, then highest mean confidence.
    primary = max(
        per_relation,
        key=lambda r: (len(papers_per_relation[r]), sum(per_relation[r]) / len(per_relation[r])),
    )
    n_support = len(papers_per_relation[primary])
    n_total = len(papers)
    mean_conf = sum(per_relation[primary]) / len(per_relation[primary])

    components = {
        "support": _clamp(math.log1p(n_support) / math.log1p(SUPPORT_SATURATION)),
        "confidence": _clamp((mean_conf - CONFIDENCE_FLOOR) / (1.0 - CONFIDENCE_FLOOR)),
        "consistency": n_support / n_total if n_total else 0.0,
        "specificity": 0.5 if primary in _NON_SPECIFIC else (1.0 if is_directional_relation(primary) else 0.75),
    }
    score = sum(WEIGHTS[k] * v for k, v in components.items())
    return {
        "score": round(_clamp(score), 3),
        "primary_relation": primary,
        "n_support": n_support,
        "n_papers": n_total,
        "confidence": round(mean_conf, 3),
        "components": {k: round(v, 3) for k, v in components.items()},
    }


def edge_evidence_score(edge_attr: dict) -> float | None:
    profile = edge_evidence_profile(edge_attr)
    return None if profile is None else profile["score"]


def annotate_evidence_ranks(graph) -> int:
    """Store ``evidence_score`` / ``evidence_rank`` / ``evidence_support`` on every
    semantic edge of ``graph`` (in place). Returns the number of scored edges.

    ``evidence_rank`` is the fraction of scored edges whose score is strictly
    lower, so the slider value "hide the weakest X %" is simply
    ``evidence_rank < X``. Ranks are computed over the graph as given -- call this
    on the full graph *before* degree / weight filters so that the meaning of a
    slider position does not drift as other filters change.
    """
    scored: list[tuple[float, tuple]] = []
    for u, v, attr in graph.edges(data=True):
        profile = edge_evidence_profile(attr)
        if profile is None:
            for key in ("evidence_score", "evidence_rank", "evidence_support"):
                attr.pop(key, None)
            continue
        attr["evidence_score"] = profile["score"]
        attr["evidence_support"] = profile["n_support"]
        scored.append((profile["score"], (u, v)))
    if not scored:
        return 0
    scores = sorted(s for s, _ in scored)
    n = len(scores)
    for score, (u, v) in scored:
        graph.edges[u, v]["evidence_rank"] = round(bisect.bisect_left(scores, score) / n, 4)
    return n


def remove_weak_evidence_edges(graph, hide_fraction: float) -> int:
    """Remove semantic edges in the weakest ``hide_fraction`` of evidence ranks.

    Expects :func:`annotate_evidence_ranks` to have run on the full graph.
    Non-semantic (co-occurrence / community) edges are never removed.
    """
    if not hide_fraction or hide_fraction <= 0:
        return 0
    weak = [
        (u, v)
        for u, v, attr in graph.edges(data=True)
        if isinstance(attr.get("evidence_rank"), int | float) and attr["evidence_rank"] < hide_fraction
    ]
    graph.remove_edges_from(weak)
    return len(weak)
