"""Directional multi-hop path search (A -> B) in the Graph tab.

Allows researchers to explicitly specify a Start node (A) and an End node (B),
choose a hop limit (total or per segment) and whether to strictly follow directional relation
arrows, and discover ranked multi-hop paths across the full session graph.
Missing nodes/edges are added to the Cytoscape canvas and highlighted via the
shared ``twohop-highlight-paths`` / ``.path-focus-btn`` spotlight mechanism.
"""
from __future__ import annotations

import json
import math
import re
import time

from dash import Input, Output, State, callback_context, dcc, html, no_update
from dash.exceptions import PreventUpdate

from netmedex.cytoscape_js import _extract_primary_relation
from netmedex.edge_direction import edge_source_node
from netmedex.path_corpus import configured_corpus
from netmedex.path_discovery import (
    Route,
    Specificity,
    article_id,
    directional_events,
    hub_cost,
    retain_candidates,
    select_paths,
    shortlist,
)
from netmedex.path_evidence import PathEvidence
from netmedex.question_focus import (
    HUB_PENALTY,
    concept_intermediates,
    is_generic_intermediate,
    is_generic_node,
    is_generic_species,
    is_mechanism_node,
)
from netmedex.relation_types import is_directional_relation
from netmedex.utils import is_lncrna_node, is_mirna_node, is_snp_node
from webapp.callbacks.graph_utils import get_anchor_nodes, load_graph_cached
from webapp.callbacks.node_connect import (
    MAX_EXPAND_HISTORY,
    MAX_SEARCH_OPTIONS,
    _apply_restored_positions,
    _build_highlight_paths_and_pills,
    _extract_shown_positions,
    _snapshot_cy_positions,
    build_path_elements,
    search_nodes,
)
from webapp.utils import SessionPathError, resolve_session_savepath

MAX_DFS_EXPANSIONS = 15000
MAX_RESULT_PATHS = 10
GROUP_VALUE_PREFIX = "__group__:"
MAX_CANDIDATES_PER_DEPTH = 1000
# Added to an intermediate's cost when it is a disease, process or other concept
# rather than a molecular entity. Chosen by sweep over eight saved sessions; see
# order_molecular_first for why these paths are demoted and never excluded.
CONCEPT_PENALTY = 0.6
PATH_MODE_PRESETS: dict[str, dict] = {
    "explore": {
        "strict_direction": False,
        "exclude_generic": False,
        "max_hops": 3,
        "rank_mode": "balanced",
    },
    "verify": {
        "strict_direction": True,
        "exclude_generic": True,
        "max_hops": 3,
        "rank_mode": "question",
    },
}


def resolve_path_mode_preset(trigger_id: str) -> tuple[bool, bool, int, str, bool, bool] | None:
    """Return ``(strict_direction, exclude_generic, max_hops, rank_mode, explore_outline, verify_outline)``."""
    if trigger_id == "path-mode-explore-btn":
        preset = PATH_MODE_PRESETS["explore"]
        return (
            preset["strict_direction"],
            preset["exclude_generic"],
            preset["max_hops"],
            preset["rank_mode"],
            False,
            True,
        )
    if trigger_id == "path-mode-verify-btn":
        preset = PATH_MODE_PRESETS["verify"]
        return (
            preset["strict_direction"],
            preset["exclude_generic"],
            preset["max_hops"],
            preset["rank_mode"],
            True,
            False,
        )
    return None


def _fill_mechanistic_quota(G, selected, routes, protected, top_k, is_multi, *, evidence_key=None):
    """Reserve part of the display for paths whose every intermediate is molecular.

    The cost penalty alone barely moves this: measured over 44 endpoint pairs it
    surfaced 2 more molecular paths out of 241, because select_paths fills its
    slots by diversity quotas, not by cost. Yet 58 further molecular paths sat
    just below the display limit on 8 of those pairs. So rank them separately
    and swap them in for the weakest concept paths, keeping the total at top_k.
    """
    quota = max(1, top_k // 2)
    shown = {tuple(item["path"]) for item in selected}
    have = sum(1 for item in selected if not concept_intermediates(G, item["path"], protected))
    if have >= quota or len(selected) < top_k:
        return selected
    pool = [r for r in routes if not concept_intermediates(G, r.path, protected)]
    if len(pool) <= have:
        return selected
    ranked = select_paths(pool, quota, is_multi, evidence_key=evidence_key)
    extra = [item for item in ranked if tuple(item["path"]) not in shown][: quota - have]
    if not extra:
        return selected
    # Drop the weakest concept paths, never a molecular one already shown.
    keep = [item for item in selected if not concept_intermediates(G, item["path"], protected)]
    concepts = [item for item in selected if concept_intermediates(G, item["path"], protected)]
    return keep + extra + concepts[: top_k - len(keep) - len(extra)]


def order_molecular_first(G, items, protected=()):
    """Mark concept-level paths and float the mechanistic ones to the top.

    Reordering only: nothing is dropped, so a sparse query keeps the paths it
    has. The sort is stable, so each group keeps its ranked order. Measured on
    eight saved sessions, barring concept intermediates outright emptied 19 of
    44 endpoint pairs, which is why they are demoted rather than excluded.
    """
    for item in items:
        concepts = concept_intermediates(G, item["path"], protected)
        if concepts:
            item["concept_nodes"] = [str(n) for n in concepts]
        else:
            item.pop("concept_nodes", None)
    items.sort(key=lambda item: bool(item.get("concept_nodes")))
    return sum(1 for item in items if not item.get("concept_nodes"))


def format_no_paths_message(
    src_label: str,
    tgt_label: str,
    hops: int,
    *,
    via_note: str = "",
    per_segment: bool = False,
    tip: str = "",
    generic_skipped: int = 0,
    exclude_generic: bool = True,
    report: str = "",
) -> str:
    """Format a zero-result Path Finder message with actionable guidance first."""
    seg_note = " per segment" if per_segment else ""
    headline = f"No paths found{via_note} from {src_label} → {tgt_label} within {hops} hops{seg_note}."
    actions: list[str] = []
    if tip:
        actions.append(tip.strip())
    if exclude_generic and generic_skipped > 0:
        noun = "node" if generic_skipped == 1 else "nodes"
        skipped_note = f"{generic_skipped} generic intermediate {noun} skipped"
        if not tip or "Exclude generic intermediates" not in tip:
            actions.append(
                f"{skipped_note} — try turning off 'Exclude generic intermediates' (or switch to Explore) to allow broad terms."
            )
        else:
            actions[0] = f"{skipped_note}. {actions[0]}"
    elif not actions:
        actions.append("Try switching to Explore mode, turning off 'Follow arrows', or increasing Max hops.")

    lines = [headline, f"Suggestion: {' '.join(actions)}"]
    if report:
        lines.append(report)
    return "\n".join(lines)
_GROUP_FAMILY_TERMS = {
    "mirna", "mirnas", "microrna", "micrornas",
    "lncrna", "lncrnas",
    "circrna", "circrnas",
    "snp", "snps",
}


def _hop_direction(G, u, v, events=None) -> str:
    """Return 'forward' (u -> v), 'backward' (v -> u), or 'undirected'."""
    data = G.edges[u, v]
    forward, backward = events if events is not None else directional_events(data, u, v)
    if forward:
        return "forward"
    if backward:
        return "backward"
    relation, _ = _extract_primary_relation(data) if data.get("relations") else ("", 0.0)
    if relation and is_directional_relation(relation):
        src = edge_source_node(G, u, v, data)
        if src == u:
            return "forward"
        if src == v:
            return "backward"
    return "undirected"


def _edge_bib_metrics(G, u, v) -> tuple[int, int]:
    """Return ``(total_citations, max_year)`` across the edge's supporting PMIDs."""
    meta_all = (G.graph.get("pmid_metadata") or {}) if hasattr(G, "graph") else {}
    if not meta_all:
        return 0, 0
    data = G.edges[u, v]
    pmids = list((data.get("relations") or {}).keys()) or list(data.get("pmids") or [])
    citations = {}
    max_yr = 0
    for p in pmids:
        paper = article_id(p)
        m = meta_all.get(p) or meta_all.get(str(p)) or meta_all.get(paper)
        if not isinstance(m, dict):
            continue
        c = m.get("citation_count")
        if isinstance(c, int | float) and c > 0:
            citations[paper] = max(citations.get(paper, 0), int(c))
        ym = re.search(r"(\d{4})", str(m.get("date") or ""))
        if ym:
            yr = int(ym.group(1))
            if yr > max_yr:
                max_yr = yr
    return sum(citations.values()), max_yr


def _hop_cost(
    G,
    u,
    v,
    direction: str,
    rank_mode: str = "balanced",
    latest_year: int = 0,
) -> float:
    """Lower is better: rewards paper support & forward direction before context adjustments.

    ``rank_mode`` adjusts preference:
    - ``"balanced"``: standard support + direction
    - ``"impact"``: strongly favors high-citation edges
    - ``"recent"``: strongly favors recently published edges
    """
    data = G.edges[u, v]
    support = len({article_id(p) for p in data.get("relations") or ()}) or 1
    cost = 1.0 + 1.0 / support
    if direction == "forward":
        cost -= 0.25
    elif direction == "undirected":
        cost += 0.20
    else:  # backward (only reached when strict_direction=False)
        cost += 0.75

    # Evidence consensus weighting: reward Original Research / Clinical Study support
    # and mildly penalize Review-Only edges so experimental consensus ranks higher.
    pmid_meta = (G.graph.get("pmid_metadata") or {}) if hasattr(G, "graph") else {}
    if pmid_meta:
        edge_pmids = {str(p) for p in (data.get("relations") or {})} | {
            str(p) for p in (data.get("pmids") or [])
        }
        original = set()
        review = set()
        for p in edge_pmids:
            paper = article_id(p)
            m = pmid_meta.get(p) or pmid_meta.get(paper)
            if not isinstance(m, dict):
                continue
            if m.get("is_review") is True or str(m.get("study_category") or "").lower() == "review":
                review.add(paper)
            elif m.get("study_category"):
                original.add(paper)
        orig_cnt = len(original - review)
        if orig_cnt >= 2:
            cost -= 0.18
        elif orig_cnt == 1:
            cost -= 0.08
        elif review:
            cost += 0.15

    if rank_mode in ("impact", "recent"):
        total_cites, max_yr = _edge_bib_metrics(G, u, v)
        if rank_mode == "impact":
            # Reward higher total citations across supporting papers (up to -1.2 cost)
            cost -= min(1.2, 0.22 * math.log1p(total_cites))
        elif rank_mode == "recent":
            if max_yr > 0 and latest_year > 0:
                age = max(0, latest_year - max_yr)
                # Newest papers get a strong bonus; older papers incur age penalty
                cost += min(1.5, age * 0.12) - 0.5
            else:
                cost += 0.5
    return cost


def _node_matches_group_expr(d: dict, node_id, expr: str) -> bool:
    """Return True if node ``(d, node_id)`` matches ``@type``, ``@type:prefix``,
    or RNA/SNP family keywords (``miRNA``, ``lncRNA``, ``circRNA``, ``SNP``)."""
    low = (expr or "").strip().lower()
    if not low:
        return False
    name = str(d.get("name", ""))
    ntype = str(d.get("type", ""))
    aliases = d.get("aliases")
    haystacks = [
        name.lower(),
        str(node_id).lower(),
        *(str(a).lower() for a in (aliases or ()) if a),
    ]
    if low in {"mirna", "mirnas", "microrna", "micrornas"}:
        return is_mirna_node(name, aliases=aliases, node_type=ntype)
    if low in {"lncrna", "lncrnas"}:
        return is_lncrna_node(name, aliases=aliases, node_type=ntype)
    if low in {"circrna", "circrnas"}:
        return any("circ" in h for h in haystacks)
    if low in {"snp", "snps"}:
        return is_snp_node(name, aliases=aliases, node_type=ntype)
    if low.startswith("@"):
        body = low[1:].strip()
        want_type, _, prefix = body.partition(":")
        want_type = want_type.strip()
        prefix = prefix.strip()
        ntype_low = ntype.lower()
        type_ok = bool(want_type) and (
            ntype_low == want_type or (len(want_type) >= 3 and ntype_low.startswith(want_type))
        )
        if not type_ok:
            return False
        if not prefix:
            return True
        if prefix in {"mirna", "microrna"}:
            return is_mirna_node(name, aliases=aliases, node_type=ntype)
        if prefix == "lncrna":
            return is_lncrna_node(name, aliases=aliases, node_type=ntype)
        if prefix == "circrna":
            return any("circ" in h for h in haystacks)
        return any(prefix in h for h in haystacks)
    return False


def _matches_via_filter(G, node_id, via_filter: str | None) -> bool:
    """Check whether an intermediate node matches a user-supplied Via filter.

    Supports dropdown group values (``__group__:@gene``, ``__group__:miRNA``),
    exact selected node IDs, ``@Type`` / ``@Type:prefix`` shorthands, and
    free-text / RNA-family queries.
    """
    raw = (via_filter or "").strip()
    if not raw or raw == "__noop__":
        return True
    if raw.startswith(GROUP_VALUE_PREFIX):
        expr = raw[len(GROUP_VALUE_PREFIX) :].strip()
        return _node_matches_group_expr(G.nodes[node_id], node_id, expr) if expr else True
    if raw in G or str(raw) in G:
        return str(node_id) == str(raw)

    q = raw.lower()
    data = G.nodes[node_id]
    if q.startswith("@") or q in _GROUP_FAMILY_TERMS:
        return _node_matches_group_expr(data, node_id, q)

    haystacks = [
        str(data.get("name", "")).lower(),
        str(node_id).lower(),
        *(str(a).lower() for a in (data.get("aliases") or ()) if a),
    ]
    terms = [q]
    if q in {"long non-coding rna", "long noncoding rna"}:
        terms = [
            "lnc", "linc", "malat1", "hotair", "neat1", "xist", "gas5",
            "meg3", "h19", "pvt1", "tug1", "snhg", "uca1", "crnde",
        ]
    elif q in {"circular rna"}:
        terms = ["circ", "hsa_circ"]
    return any(t in h for h in haystacks for t in terms)


def _match_group_expression(G, expr: str) -> list:
    """Resolve a group query like ``@gene:mi``, ``@chemical``, or ``miRNA`` into node IDs."""
    raw = (expr or "").strip()
    if not raw:
        return []

    matched = [
        n
        for n, d in G.nodes(data=True)
        if not is_generic_node(d, n)
        and _node_matches_group_expr(d, n, raw)
    ]
    matched.sort(key=lambda n: (-G.degree(n), str(n)))
    return matched


def resolve_endpoint_nodes(G, spec: str | None) -> tuple[list, str]:
    """Resolve either a single node ID or a ``__group__:<expr>`` endpoint spec."""
    if not spec or not isinstance(spec, str):
        return [], ""
    if not spec.startswith(GROUP_VALUE_PREFIX):
        if spec in G:
            return [spec], str(G.nodes[spec].get("name", spec))
        return [], spec
    expr = spec[len(GROUP_VALUE_PREFIX) :].strip()
    nodes = _match_group_expression(G, expr)
    return nodes, f"{expr} ({len(nodes)})"


def _normalize_via_filters(
    via_filter: str | None = None,
    via_filters: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Normalize single and/or multiple Via filter specs into a clean ordered list."""
    raw_items: list[str] = []
    if via_filter is not None:
        raw_items.append(via_filter)
    if via_filters:
        raw_items.extend(via_filters)
    cleaned: list[str] = []
    for item in raw_items:
        s = str(item).strip() if item is not None else ""
        if s and s != "__noop__":
            cleaned.append(s)
    return cleaned


def _format_via_display(G, raw: str) -> str:
    """Format a single Via spec for human-readable status messages."""
    if not raw:
        return ""
    if raw.startswith(GROUP_VALUE_PREFIX):
        return raw[len(GROUP_VALUE_PREFIX) :].strip()
    if raw in G:
        return str(G.nodes[raw].get("name", raw))
    return raw


def _advance_segments(states, node, depth, limit, via_sets, ordered, target_distance):
    """Keep all feasible Via assignments without duplicating the path.

    A group can match several nodes along one path. For each mask the latest
    valid boundary leaves the most room to reach the next Via or the end.
    """
    latest = {}
    for mask, boundary in states:
        if depth - boundary > limit:
            continue
        if depth - boundary < limit:
            latest[mask] = max(latest.get(mask, 0), boundary)
        for index, matches in enumerate(via_sets):
            bit = 1 << index
            if mask & bit:
                continue
            if node in matches:
                latest[mask | bit] = depth
            if ordered:
                break
    return tuple(
        (mask, boundary) for mask, boundary in latest.items()
        if target_distance <= boundary + limit * (len(via_sets) + 1 - mask.bit_count()) - depth
    )


def find_multi_endpoint_paths(
    G,
    sources: list | set,
    targets: list | set,
    max_hops: int = 3,
    strict_direction: bool = True,
    top_k: int = MAX_RESULT_PATHS,
    via_filter: str | None = None,
    rank_mode: str = "balanced",
    via_filters: list[str] | tuple[str, ...] | None = None,
    via_ordered: bool = True,
    coverage: dict | None = None,
    excluded_intermediates=(),
    observe=None,
    alternatives: dict | None = None,
    suggestions: list | None = None,
    text_evidence: bool = True,
    exploration: list | None = None,
    supplemental: dict | None = None,
    exclude_generic: bool = False,
    per_segment: bool = False,
    concept_penalty: float = CONCEPT_PENALTY,
) -> list[dict]:
    """Find top-k ranked simple paths from any node in ``sources`` to any node in ``targets``.

    The UI enables exclude_generic. Historical replays retain the previous default.
    Optional observe(stage, path_tuple) receives completed, retained and displayed paths.
    Pass an empty suggestions list to receive additional molecular candidates
    separately from top_k. Pass exploration=[] for up to six further hypotheses.
    Neither list contributes to the displayed-path count.
    Share a bounded, multi-strategy frontier across endpoints at each depth.
    Supports 1 or more ``via_filters`` with either ordered (``Via 1 -> Via 2``)
    or unordered (``Any order``) intermediate matching and remaining-hop pruning.
    """
    if exploration is not None:
        exploration.clear()
    if suggestions is not None:
        suggestions.clear()
    if alternatives is not None:
        alternatives.clear()
    report = coverage if coverage is not None else {}
    report.clear()
    report.update(
        exclude_generic=exclude_generic,
        generic_skipped=0,
        documents=0,
        suggested=0,
        expanded=0,
        skipped=0,
        candidates=0,
        retained=0,
        displayed=0,
        quoted=0,
        shared=0,
        depths=[],
    )
    source_list = sorted({s for s in sources if s in G}, key=str)
    target_set = {t for t in targets if t in G}
    source_set = set(source_list)
    if not source_list or not target_set or (len(source_set) == 1 and source_set == target_set):
        return []

    max_hops = max(1, min(int(max_hops or 3), 5))
    active_vias = _normalize_via_filters(via_filter, via_filters)
    num_vias = len(active_vias)
    segment_limit = max_hops if per_segment and num_vias else None
    if segment_limit:
        report["segment_limit"] = segment_limit
        max_hops = segment_limit * (num_vias + 1)
        report["total_limit"] = max_hops
    if num_vias > 0 and max_hops < num_vias + 1:
        return []

    via_sets = [{n for n in G.nodes() if _matches_via_filter(G, n, vf)} for vf in active_vias]
    if any(not vs for vs in via_sets):
        return []
    protected = get_anchor_nodes(G)
    for vf, nodes in zip(active_vias, via_sets, strict=True):
        if not vf.startswith(("@", GROUP_VALUE_PREFIX)) and vf.lower() not in _GROUP_FAMILY_TERMS:
            protected.update(nodes)
    stats = Specificity(G)
    report["documents"] = stats.size
    # Lower bounds only. Ignoring arrows here cannot prune a valid directed path.
    distance = dict.fromkeys(target_set, 0)
    layer = target_set
    for depth in range(1, max_hops + 1):
        layer = {v for u in layer for v in G.neighbors(u) if v not in distance}
        distance.update(dict.fromkeys(layer, depth))
        if not layer:
            break

    mode = rank_mode if rank_mode in ("balanced", "impact", "recent") else "balanced"
    is_multi = len(source_set) > 1 or len(target_set) > 1
    expansion_budget = MAX_DFS_EXPANSIONS * 2 if (num_vias > 0 or is_multi) else MAX_DFS_EXPANSIONS

    latest_year = 0
    if mode == "recent" and hasattr(G, "graph"):
        for m in (G.graph.get("pmid_metadata") or {}).values():
            if isinstance(m, dict):
                ym = re.search(r"(\d{4})", str(m.get("date") or ""))
                if ym:
                    latest_year = max(latest_year, int(ym.group(1)))

    neighbor_cache = {}
    generic_skipped = set()
    generic_check = is_generic_intermediate if exclude_generic else is_generic_species

    def _neighbors(u, remaining):
        # At the last hop inspect only endpoints. Avoid scoring every adjacent
        # edge of every frontier node just to discard it on distance.
        key = (u, remaining)
        if key in neighbor_cache:
            return neighbor_cache[key]
        neighbors = []
        adjacent = G.neighbors(u)
        if not remaining and len(target_set) < G.degree(u):
            adjacent = (v for v in target_set if G.has_edge(u, v))
        for v in adjacent:
            if distance.get(v, max_hops + 1) > remaining or (
                v in source_set and v not in target_set
            ):
                continue
            intermediate = v not in target_set
            if intermediate:
                if v in excluded_intermediates:
                    continue
                if generic_check(G.nodes[v], v):
                    generic_skipped.add(v)
                    continue
            data = G.edges[u, v]
            events = directional_events(data, u, v)
            direction = _hop_direction(G, u, v, events)
            if strict_direction and direction == "backward":
                continue
            forward = direction == "forward"
            papers = frozenset(p for _, p in events[0])
            quoted = bool(papers)
            penalty = (
                hub_cost(G, v, protected, quoted, forward, HUB_PENALTY) if intermediate else 0
            )
            if intermediate and v not in protected and not is_mechanism_node(G.nodes[v], v):
                # Demote a concept step while the frontier is still being built,
                # so a molecular path ranked past the display limit can take its
                # place. Smaller than hub_cost's 1.4 for a generic node: a
                # concept link is weaker evidence, not noise. It is left out of
                # Route.neutral, so shortlist's hub-neutral queue still carries
                # concept paths forward and sparse queries keep their results.
                penalty += concept_penalty
            rarity = stats.idf(v) if intermediate else 0
            base = _hop_cost(G, u, v, direction, mode, latest_year)
            base -= 0.65 * quoted + 0.35 * stats.npmi(u, v) + 0.25 * rarity
            neighbors.append((v, base, penalty, rarity, papers, forward))
        neighbors.sort(key=lambda row: str(row[0]))
        neighbor_cache[key] = neighbors
        return neighbors

    results = []
    ordered_mode = via_ordered or num_vias <= 1
    done_state = 0 if num_vias == 0 else (num_vias if ordered_mode else (1 << num_vias) - 1)

    full_mask = (1 << num_vias) - 1

    def _satisfied_count(state) -> int:
        if segment_limit:
            return max(mask.bit_count() for mask, _ in state)
        return state if ordered_mode else state.bit_count()

    # Explore hop-by-hop (depth 0 .. max_hops-1) so deeper hop limits
    # systematically search longer chains in one pass across all group endpoints.
    base_budget = max(1, expansion_budget // max_hops)
    initial = ((0, 0),) if segment_limit else 0
    frontier = [Route((s,), initial) for s in source_list if s in distance]

    def trim(routes, limit):
        if len(routes) > limit:
            report["skipped"] += len(routes) - limit
            return shortlist(routes, limit, _satisfied_count)
        return routes

    base_limit = max(top_k, MAX_CANDIDATES_PER_DEPTH)
    skipped_before = 0
    for depth in range(max_hops):
        if not frontier:
            break
        # Carry unused shares forward without increasing the total search cap.
        per_depth_budget = base_budget * (depth + 1) - report["expanded"]
        candidate_limit = base_limit * (depth + 1) - len(results)
        before = report["candidates"]
        next_frontier = []
        completed = []
        remaining_hops = max_hops - (depth + 1)
        active = trim(list(dict.fromkeys(frontier)), per_depth_budget)
        skipped_here = report["skipped"] - skipped_before
        skipped_before = report["skipped"]
        for route in active:
            report["expanded"] += 1
            path, via_state = route.path, route.state
            for v, *weights in _neighbors(path[-1], remaining_hops):
                if v in path or distance[v] > remaining_hops:
                    continue
                if v in target_set:
                    if segment_limit:
                        valid = any(
                            mask == full_mask and depth + 1 - boundary <= segment_limit
                            for mask, boundary in via_state
                        )
                    else:
                        valid = via_state == done_state
                    if valid:
                        report["candidates"] += 1
                        completed.append(route.extend(v, via_state, *weights))
                        if observe is not None:
                            observe("completed", completed[-1].path)
                        if len(completed) >= 4 * candidate_limit:
                            completed = retain_candidates(completed, candidate_limit, _satisfied_count)
                elif remaining_hops:
                    if segment_limit:
                        advanced = _advance_segments(
                            via_state, v, depth + 1, segment_limit, via_sets, ordered_mode, distance[v]
                        )
                        next_states = [advanced] if advanced else []
                    elif num_vias == 0:
                        next_states = [0]
                    elif ordered_mode:
                        ns = (
                            via_state + 1
                            if (via_state < num_vias and v in via_sets[via_state])
                            else via_state
                        )
                        next_states = [ns] if remaining_hops >= (num_vias - ns) + 1 else []
                    else:
                        hits = [
                            i
                            for i in range(num_vias)
                            if not (via_state & (1 << i)) and v in via_sets[i]
                        ]
                        candidates = [via_state | (1 << i) for i in hits] if hits else [via_state]
                        next_states = [
                            nm
                            for nm in candidates
                            if remaining_hops >= (num_vias - nm.bit_count()) + 1
                        ]
                    for ns in next_states:
                        next_frontier.append(route.extend(v, ns, *weights))
            if len(next_frontier) > 4 * (per_depth_budget + base_budget):
                next_frontier = trim(next_frontier, per_depth_budget + base_budget)
        retained = retain_candidates(completed, candidate_limit, _satisfied_count)
        if observe is not None:
            for route in retained:
                observe("retained", route.path)
        results.extend(retained)
        report["depths"].append(
            {
                "hops": depth + 1,
                "expanded": len(active),
                "budget": per_depth_budget,
                "skipped": skipped_here,
                "completed": report["candidates"] - before,
                "retained": len(retained),
                "limit": candidate_limit,
            }
        )
        frontier = next_frontier

    evidence = PathEvidence(G) if rank_mode == "question" else None
    selected = select_paths(
        results, top_k, is_multi, suggestions=suggestions, text_evidence=text_evidence,
        evidence_key=evidence.key if evidence else None,
        exploration=exploration,
        supplemental=supplemental,
        bridge_graph=G if mode == "balanced" and strict_direction else None,
    )
    if evidence:
        for item in selected:
            item["balanced_cost"] = item["rank_cost"]
    selected = _fill_mechanistic_quota(
        G, selected, results, protected, top_k, is_multi,
        evidence_key=evidence.key if evidence else None,
    )
    if evidence:
        for item in selected:
            item.setdefault("balanced_cost", item["rank_cost"])
    mechanistic = order_molecular_first(G, selected, protected)
    for extra in (suggestions, exploration):
        if extra:
            order_molecular_first(G, extra, protected)
    if alternatives is not None:
        visible = {n for item in selected for n in item["path"][1:-1]}
        for route in sorted(results, key=lambda r: r.rank):
            for n in route.path[1:-1]:
                if n not in visible:
                    alternatives.setdefault(n, route.path)
    if observe is not None:
        for item in selected:
            observe("displayed", tuple(item["path"]))
    report.update(
        generic_skipped=len(generic_skipped),
        mechanistic=mechanistic,
        retained=len(results),
        displayed=len(selected),
        suggested=len(suggestions or []),
        explored=len(exploration or []),
        supplemental_used=sum(bool(r["exploration"]["supplemental"]) for r in exploration or []),
        text_supported=sum("text_support" in r for r in selected + (suggestions or [])),
        shared=sum(bool(r["shared_pmids"]) and r["hop_count"] > 1 for r in selected),
        quoted=sum(r["quoted_hops"] == r["hop_count"] for r in selected),
    )
    return selected


def coverage_text(report, hops):
    limit = f"≤{hops} hops"
    if report.get("segment_limit"):
        limit += f" per segment (≤{report['total_limit']} total)"
    text = (
        f"Coverage · {limit} · {report['expanded']} partial paths expanded · "
        f"{report['candidates']} candidates · {report['retained']} retained · "
        f"{report['displayed']} shown · {report['quoted']} with aligned quotes on every step. "
        f"{report['shared']} multi-step paths with a common PMID. "
        "Groups omit generic terms."
    )
    if report.get("exclude_generic"):
        count = report["generic_skipped"]
        noun = "node" if count == 1 else "nodes"
        text += f" Generic intermediates excluded ({count} distinct {noun} skipped)."
    else:
        text += " Generic hosts excluded."
    shown = report.get("displayed", 0)
    if shown:
        mechanistic = report.get("mechanistic", shown)
        text += (
            f" {mechanistic} of {shown} shown route only through genes, proteins, chemicals or "
            "pathways and are listed first; the rest pass through a disease, process or other "
            "concept and are kept but ranked below."
        )
    if report.get("explored"):
        text += f" {report['explored']} separate exploratory hypotheses."
    if report.get("text_supported"):
        text += (f" {report['text_supported']} paths including additional candidates have "
                 "cross-paper co-mentions. Direction is unverified.")
    if report["documents"] < 2:
        text += " Insufficient article data for NPMI and IDF."
    if report["skipped"]:
        text += f" ⚠ Search budget reached, {report['skipped']} partial paths skipped. Additional paths may exist."
    if report["retained"] < report["candidates"]:
        text += " ⚠ Candidate limit reached before diversity ranking."
    return text


def find_directional_paths(
    G,
    source,
    target,
    max_hops: int = 3,
    strict_direction: bool = True,
    top_k: int = MAX_RESULT_PATHS,
    via_filter: str | None = None,
    rank_mode: str = "balanced",
    via_filters: list[str] | tuple[str, ...] | None = None,
    via_ordered: bool = True,
    coverage: dict | None = None,
    observe=None,
    suggestions: list | None = None,
    text_evidence: bool = True,
    exploration: list | None = None,
    supplemental: dict | None = None,
    exclude_generic: bool = False,
    per_segment: bool = False,
) -> list[dict]:
    """Find top-k ranked simple paths from ``source`` to ``target`` with a total or per-segment hop limit."""
    return find_multi_endpoint_paths(
        G,
        [source],
        [target],
        exclude_generic=exclude_generic,
        max_hops=max_hops,
        per_segment=per_segment,
        strict_direction=strict_direction,
        top_k=top_k,
        via_filter=via_filter,
        rank_mode=rank_mode,
        via_filters=via_filters,
        via_ordered=via_ordered,
        coverage=coverage,
        observe=observe,
        suggestions=suggestions,
        text_evidence=text_evidence,
        exploration=exploration,
        supplemental=supplemental,
    )


def _default_node_options(G, shown_ids: set | None = None, limit: int = MAX_SEARCH_OPTIONS) -> list[dict]:
    """Top group shortcuts + anchor + highest-degree nodes so dropdowns are immediately usable."""
    anchors = get_anchor_nodes(G)
    out = []
    for fam in ("miRNA", "lncRNA", "circRNA"):
        nodes = _match_group_expression(G, fam)
        if len(nodes) >= 2:
            out.append({
                "label": f"✦ Group: {fam} ({len(nodes)} nodes)",
                "value": f"{GROUP_VALUE_PREFIX}{fam}",
            })
    rows = []
    for n, d in G.nodes(data=True):
        if is_generic_species(d, n):
            continue
        if n not in anchors and is_generic_node(d, n):
            continue
        name = str(d.get("name", n))
        ntype = str(d.get("type", ""))
        deg = G.degree(n)
        rows.append((0 if n in anchors else 1, -deg, name.lower(), n, name, ntype, deg))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    for _, _, _, n, name, ntype, deg in rows[:limit]:
        in_view = " · [In View]" if (shown_ids and (n in shown_ids or str(n) in shown_ids)) else ""
        out.append({
            "label": f"{name}  ·  {ntype}  ·  {deg} links{in_view}",
            "value": n,
        })
    return out


def _available_type_group_options(G, query: str) -> list[dict]:
    """List ``@NodeType`` group shortcuts present in ``G`` matching a prefix like ``@`` or ``@g``."""
    raw = (query or "").strip()
    if not raw.startswith("@") or ":" in raw:
        return []
    prefix = raw[1:].strip().lower()
    counts: dict[str, int] = {}
    for n, d in G.nodes(data=True):
        if is_generic_node(d, n):
            continue
        ntype = str(d.get("type", "")).strip()
        if not ntype:
            continue
        if prefix and not ntype.lower().startswith(prefix):
            continue
        counts[ntype] = counts.get(ntype, 0) + 1
    out = []
    for ntype, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())):
        out.append({
            "label": f"✦ Group: @{ntype} ({cnt} nodes)",
            "value": f"{GROUP_VALUE_PREFIX}@{ntype}",
            "search": f"{raw} @{ntype} {ntype}",
        })
    return out


def _build_suggest_options(
    G,
    search_value: str | None,
    *,
    shown_ids: set | None = None,
    current_value=None,
    current_options=None,
) -> list[dict]:
    """Build dropdown options for Path Finder endpoints, including @Type & family groups."""
    q = (search_value or "").strip()
    if len(q) < 1:
        found = _default_node_options(G, shown_ids=shown_ids)
    elif q.startswith("@"):
        if ":" not in q:
            found = _available_type_group_options(G, q)
            if not found:
                found = [{
                    "label": f"0 nodes match {q} in this graph (try @Gene, @Chemical, @Disease...)",
                    "value": "__noop__",
                    "disabled": True,
                    "search": q,
                }]
        else:
            grp_nodes, _ = resolve_endpoint_nodes(G, f"{GROUP_VALUE_PREFIX}{q}")
            if grp_nodes:
                found = [{
                    "label": f"✦ Group: {q} ({len(grp_nodes)} nodes)",
                    "value": f"{GROUP_VALUE_PREFIX}{q}",
                    "search": q,
                }]
                for n in grp_nodes[:15]:
                    d = G.nodes[n]
                    name = str(d.get("name", n))
                    ntype = str(d.get("type", ""))
                    deg = G.degree(n)
                    in_view = " · [In View]" if (shown_ids and (n in shown_ids or str(n) in shown_ids)) else ""
                    found.append({
                        "label": f"  ↳ {name}  ·  {ntype}  ·  {deg} links{in_view}",
                        "value": n,
                        "search": f"{q} {name} {ntype}",
                    })
            else:
                found = [{
                    "label": f"0 nodes match {q} in this graph (try @Gene, @Chemical, @Disease...)",
                    "value": "__noop__",
                    "disabled": True,
                    "search": q,
                }]
    else:
        group_opts = []
        if q.lower() in _GROUP_FAMILY_TERMS:
            grp_nodes, _ = resolve_endpoint_nodes(G, f"{GROUP_VALUE_PREFIX}{q}")
            if grp_nodes:
                group_opts.append({
                    "label": f"✦ Group: {q} ({len(grp_nodes)} nodes)",
                    "value": f"{GROUP_VALUE_PREFIX}{q}",
                    "search": q,
                })
        found = search_nodes(G, q, shown_ids=shown_ids)
        if not found and len(q) == 1:
            ql = q.lower()
            found = [
                o for o in _default_node_options(G, shown_ids=shown_ids, limit=100)
                if ql in o["label"].lower()
            ][:MAX_SEARCH_OPTIONS]
        if group_opts:
            seen_vals = {o["value"] for o in group_opts}
            found = group_opts + [o for o in found if o["value"] not in seen_vals]
        elif q.lower() in _GROUP_FAMILY_TERMS and not found:
            found = [{
                "label": f"0 nodes match {q} in this graph (try @Gene, @Chemical, @Disease...)",
                "value": "__noop__",
                "disabled": True,
                "search": q,
            }]

    if current_value and current_value != "__noop__" and not any(o["value"] == current_value for o in found):
        kept = [o for o in (current_options or []) if o["value"] == current_value]
        if kept:
            found = kept + found
        elif str(current_value).startswith(GROUP_VALUE_PREFIX):
            _, lbl = resolve_endpoint_nodes(G, current_value)
            found = [{
                "label": f"✦ Group: {lbl}",
                "value": current_value,
            }] + found
        elif current_value in G:
            d = G.nodes[current_value]
            found = [{
                "label": f"{d.get('name', current_value)}  ·  {d.get('type', '')}  ·  {G.degree(current_value)} links",
                "value": current_value,
            }] + found
    return found


def _suggest_single_node(search_value, current_value, current_options, elements, session_data):
    try:
        G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
    except (SessionPathError, OSError):
        return no_update

    shown_ids = {
        str(el["data"].get("raw_node_id", ""))
        for el in (elements or [])
        if "raw_node_id" in el.get("data", {})
    }
    return _build_suggest_options(
        G,
        search_value,
        shown_ids=shown_ids,
        current_value=current_value,
        current_options=current_options,
    )


def revert_ephemeral_path_search(
    elements: list[dict] | None, history: list[dict] | None
) -> tuple[list[dict] | None, list[dict], int, int]:
    """Remove temporary nodes/edges added by unpinned Path Finder searches."""
    hist = list(history or [])
    ephemeral = [h for h in hist if isinstance(h, dict) and h.get("ephemeral_path_search") is True]
    if not ephemeral:
        return None, hist, 0, 0
    kept_history = [h for h in hist if not (isinstance(h, dict) and h.get("ephemeral_path_search") is True)]
    still_referenced = {
        str(cid)
        for h in kept_history
        if isinstance(h, dict)
        for cid in (h.get("nodes") or []) + (h.get("edges") or [])
    }
    drop_ids = {
        str(cid)
        for h in ephemeral
        for cid in (h.get("nodes") or []) + (h.get("edges") or [])
    } - still_referenced

    if not drop_ids or elements is None:
        return None, kept_history, 0, 0

    restore_pos = next(
        (h.get("pre_positions") for h in ephemeral if isinstance(h, dict) and h.get("pre_positions")),
        None,
    )
    next_elements = []
    dropped_nodes = 0
    dropped_edges = 0
    for el in elements:
        eid = str((el.get("data") or {}).get("id", ""))
        if eid in drop_ids:
            if "source" in (el.get("data") or {}):
                dropped_edges += 1
            else:
                dropped_nodes += 1
            continue
        next_elements.append(el)
    if restore_pos:
        next_elements = _apply_restored_positions(next_elements, restore_pos)
    return next_elements, kept_history, dropped_nodes, dropped_edges


def _node_labels(elements: list[dict]) -> list[dict]:
    """[{id, label, type}] for the node elements in ``elements``."""
    out = []
    for el in elements:
        d = el.get("data", {})
        if "source" in d or "id" not in d:
            continue
        out.append({"id": d["id"], "label": str(d.get("label") or d.get("name") or d["id"]),
                    "type": str(d.get("node_type") or "")})
    return out


def _edge_labels(new_elements: list[dict], all_elements: list[dict]) -> list[str]:
    """'A — B' for the edge elements in ``new_elements``, with node names from ``all_elements``."""
    names = {}
    for el in all_elements:
        d = el.get("data", {})
        if "source" not in d and "id" in d:
            names[d["id"]] = str(d.get("label") or d.get("name") or d["id"])
    return [
        f"{names.get(d['source'], d['source'])} — {names.get(d['target'], d['target'])}"
        for d in (el.get("data", {}) for el in new_elements) if "source" in d
    ]


def pinned_items(history: list[dict] | None) -> tuple[list[dict], list[str]]:
    """Nodes ([{id, label, type}]) and edges (['A — B']) that Pin would keep, in search order."""
    nodes, edges, seen = [], [], set()
    for h in history or []:
        if not (isinstance(h, dict) and h.get("ephemeral_path_search") is True):
            continue
        labelled = {x["id"]: x for x in h.get("node_labels") or [] if isinstance(x, dict) and "id" in x}
        for nid in h.get("nodes") or []:
            if nid not in seen:
                seen.add(nid)
                nodes.append(labelled.get(nid) or {"id": nid, "label": str(nid), "type": ""})
        edges.extend(h.get("edge_labels") or [])
    return nodes, edges


MAX_PIN_LISTED = 40


def pin_summary(nodes: list[dict], edges: list[str]):
    """Pin confirmation listing what was added: node names (with type) or, if none, the edges."""
    if nodes:
        head = f"📌 Pinned {len(nodes)} node(s) to the current network — Clear will now keep them:"
        shown = nodes[:MAX_PIN_LISTED]
        chips = [
            html.Span(
                [n["label"]] + ([html.Small(f" ({n['type']})", className="text-muted")] if n.get("type") else []),
                className="badge rounded-pill bg-light text-dark border me-1 mb-1 fw-normal",
                title=str(n["id"]),
            )
            for n in shown
        ]
        if len(nodes) > len(shown):
            chips.append(html.Span(f"+{len(nodes) - len(shown)} more", className="small text-muted"))
        body = html.Div(chips, className="d-flex flex-wrap mt-1 pinned-node-list")
    else:
        head = f"📌 Pinned {len(edges)} edge(s) to the current network — Clear will now keep them:"
        shown = edges[:MAX_PIN_LISTED]
        extra = f" +{len(edges) - len(shown)} more" if len(edges) > len(shown) else ""
        body = html.Div("; ".join(shown) + extra, className="small mt-1 pinned-edge-list")
    return html.Div([html.Div(head), body], className="small text-success fw-semibold mt-1")


def pin_ephemeral_path_search(history: list[dict] | None) -> tuple[list[dict], int]:
    """Convert unpinned Path Finder additions into permanent network additions."""
    hist = list(history or [])
    updated = []
    pinned_nodes = 0
    for h in hist:
        if isinstance(h, dict) and h.get("ephemeral_path_search") is True:
            copy_h = dict(h)
            copy_h["ephemeral_path_search"] = False
            copy_h["pinned"] = True
            pinned_nodes += len(copy_h.get("nodes") or [])
            updated.append(copy_h)
        else:
            updated.append(h)
    return updated, pinned_nodes


def _exploration_panel(graph, records, elements, shown_ids):
    children = [
        html.Strong(f"Exploratory hypotheses ({len(records)})"),
        html.Div("Outside both ranked lists. Co-mentions do not establish direction or causality. "
                 "Check species and context before combining evidence."),
    ]
    def citations(label, papers):
        return html.Div([
            f"{label} ({len(papers)}) ",
            *[html.A(f"PMID {pid}", href=f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                     className="me-2", target="_blank", rel="noopener noreferrer")
              for pid in papers[:8]],
            html.Span("More PMIDs · " + ", ".join(papers[8:])) if len(papers) > 8 else None,
        ])

    for record in records:
        info = record["exploration"]
        path = record["path"]
        _, pills = _build_highlight_paths_and_pills(
            graph, [path], elements, shown_ids, all_active=False, include_all=False,
            path_evidence={tuple(path): record},
        )
        node = info["node"]
        details = [html.Div(f"{graph.nodes[node].get('name', node)} · {node}")]
        for label, key in [(info["side"] + " edge", "papers"), ("End edge", "opposite"),
                           ("Name or alias in title on " + info["side"].lower() + " side", "titles")]:
            if info[key]:
                details.append(citations(label, info[key]))
        if info.get("supplemental"):
            details.append(citations("Additional papers for the " + info["side"].lower()
                                     + " edge only", info["supplemental"]))
        if info["other_ids"]:
            details.append(html.Div("Same name, separate IDs · " + ", ".join(info["other_ids"])))
            for peer, papers in info["peer_support"].items():
                details.append(citations(f"Opposite endpoint group with separate ID {peer}", papers))
        children.append(html.Div([
            html.Strong(info["reason"]), pills,
            html.Details([html.Summary("Evidence and identifiers"), *details]),
        ], className="mt-2"))
    return html.Div(children, className="small border-top mt-2 pt-2")


def _alternative_picker(graph, alternatives):
    options = []
    for n, path in alternatives.items():
        node = graph.nodes[n]
        label = f"{node.get('name', n)} · {node.get('type', '')} · {n}"
        options.append({"label": label, "value": json.dumps([n, path])})
    return html.Details(
        [
            html.Summary(f"Other intermediates ({len(options)})"),
            html.Div(
                "Choose an intermediate to see its best retained path. Click the path to highlight it. "
                "Co-mentions alone do not establish regulation."
            ),
            dcc.Dropdown(
                id="path-other-intermediate",
                options=options,
                placeholder="Search names, types or IDs…",
                optionHeight=52,
            ),
            html.Div(id="path-other-preview"),
        ],
        className="small mt-2",
    )


def _preview_alternative(graph, value, elements):
    """Use only graph data for evidence. The browser sends the selected route IDs."""
    try:
        node, path = json.loads(value)
        if (
            not isinstance(path, list)
            or not 3 <= len(path) <= 6
            or node not in path[1:-1]
            or len(set(path)) != len(path)
            or not all(graph.has_edge(u, v) for u, v in zip(path[:-1], path[1:], strict=True))
        ):
            return None
    except (ValueError, TypeError):
        return None
    papers = [
        {p for _, p in directional_events(graph.edges[u, v], u, v)[0]}
        for u, v in zip(path[:-1], path[1:], strict=True)
    ]
    record = {
        "quoted_hops": sum(bool(s) for s in papers),
        "shared_pmids": sorted(set.intersection(*papers)),
    }
    shown = {
        str(d["raw_node_id"]): d["id"]
        for el in elements or []
        if "raw_node_id" in (d := el.get("data", {})) and "id" in d
    }
    _, pills = _build_highlight_paths_and_pills(
        graph, [path], elements or [], shown, all_active=False, path_evidence={tuple(path): record}
    )
    return pills


def callbacks(app):
    @app.callback(
        Output("path-other-preview", "children"),
        Input("path-other-intermediate", "value"),
        State("current-session-path", "data"),
        State("cy", "elements"),
        prevent_initial_call=True,
    )
    def preview_other_intermediate(value, session_data, elements):
        if not value:
            return None
        try:
            graph = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return "Graph unavailable. Run Find Paths again."
        return _preview_alternative(graph, value, elements)

    app.clientside_callback(
        """
        function(mode) {
            const isSearch = mode === "search";
            return [
                isSearch ? { display: "none" } : { display: "block" },
                isSearch ? { display: "block" } : { display: "none" }
            ];
        }
        """,
        Output("explore-paths-pane", "style"),
        Output("explore-search-pane", "style"),
        Input("explore-mode-toggle", "value"),
    )

    # Populate initial dropdown options whenever a graph session loads or page refreshes
    @app.callback(
        Output("path-source-select", "options", allow_duplicate=True),
        Output("path-target-select", "options", allow_duplicate=True),
        Output("path-via-filter", "options", allow_duplicate=True),
        Output("path-via-filter-2", "options", allow_duplicate=True),
        Output("path-source-select", "value", allow_duplicate=True),
        Output("path-target-select", "value", allow_duplicate=True),
        Output("path-via-filter", "value", allow_duplicate=True),
        Output("path-via-filter-2", "value", allow_duplicate=True),
        Output("path-via2-container", "style", allow_duplicate=True),
        Output("path-via-add-btn", "disabled", allow_duplicate=True),
        Output("path-via-order", "value", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Output("path-keep-btn", "disabled", allow_duplicate=True),
        Output("path-keep-btn", "style", allow_duplicate=True),
        Output("path-keep-btn", "color", allow_duplicate=True),
        Output("path-keep-btn", "children", allow_duplicate=True),
        Input("current-session-path", "data"),
        State("cy", "elements"),
        prevent_initial_call="initial_duplicate",
    )
    def init_path_dropdowns(session_data, elements):
        pin_default = [html.I(className="bi bi-pin-angle me-1"), "Pin"]
        if not session_data:
            return (
                [], [], [], [],
                None, None, None, None,
                {"display": "none"}, False, "ordered",
                "", True, {"display": "none"}, "outline-success", pin_default,
            )
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return (no_update,) * 16
        shown_ids = {
            str(el["data"].get("raw_node_id", ""))
            for el in (elements or [])
            if "raw_node_id" in el.get("data", {})
        }
        opts = _default_node_options(G, shown_ids=shown_ids)
        return (
            opts, opts, opts, opts,
            None, None, None, None,
            {"display": "none"}, False, "ordered",
            "", True, {"display": "none"}, "outline-success", pin_default,
        )

    @app.callback(
        Output("path-source-select", "options", allow_duplicate=True),
        Input("path-source-select", "search_value"),
        State("path-source-select", "value"),
        State("path-source-select", "options"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_source(search_value, value, options, elements, session_data):
        if not search_value:
            return no_update
        return _suggest_single_node(search_value, value, options, elements, session_data)

    @app.callback(
        Output("path-target-select", "options", allow_duplicate=True),
        Input("path-target-select", "search_value"),
        State("path-target-select", "value"),
        State("path-target-select", "options"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_target(search_value, value, options, elements, session_data):
        if not search_value:
            return no_update
        return _suggest_single_node(search_value, value, options, elements, session_data)

    @app.callback(
        Output("path-via-filter", "options", allow_duplicate=True),
        Input("path-via-filter", "search_value"),
        State("path-via-filter", "value"),
        State("path-via-filter", "options"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_via(search_value, value, options, elements, session_data):
        if not search_value:
            return no_update
        return _suggest_single_node(search_value, value, options, elements, session_data)

    @app.callback(
        Output("path-via-filter-2", "options", allow_duplicate=True),
        Input("path-via-filter-2", "search_value"),
        State("path-via-filter-2", "value"),
        State("path-via-filter-2", "options"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_via_2(search_value, value, options, elements, session_data):
        if not search_value:
            return no_update
        return _suggest_single_node(search_value, value, options, elements, session_data)

    @app.callback(
        Output("path-hop-mode", "style"),
        Output("path-hop-mode", "value"),
        Input("path-via-filter", "value"),
        Input("path-via-filter-2", "value"),
    )
    def show_hop_mode(first, second):
        if _normalize_via_filters(via_filters=[first, second]):
            return {"display": "block"}, no_update
        return {"display": "none"}, "total"

    @app.callback(
        Output("path-hop-summary", "children"),
        Input("path-hop-mode", "value"),
        Input("path-max-hops", "value"),
        Input("path-via-filter", "value"),
        Input("path-via-filter-2", "value"),
    )
    def describe_hop_mode(mode, hops, first, second):
        count = len(_normalize_via_filters(via_filters=[first, second]))
        if mode != "segment" or not count:
            return ""
        return f"{count + 1} segments × ≤{hops} hops each · ≤{(count + 1) * hops} total"

    @app.callback(
        Output("path-via2-container", "style", allow_duplicate=True),
        Output("path-via-add-btn", "disabled", allow_duplicate=True),
        Output("path-via-filter-2", "value", allow_duplicate=True),
        Output("path-via-order", "value", allow_duplicate=True),
        Output("path-max-hops", "value", allow_duplicate=True),
        Input("path-via-add-btn", "n_clicks"),
        Input("path-via-remove-btn", "n_clicks"),
        State("path-max-hops", "value"),
        State("path-hop-mode", "value"),
        prevent_initial_call=True,
    )
    def toggle_via_2_row(_add_clicks, _remove_clicks, max_hops, hop_mode):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        if trig == "path-via-add-btn":
            next_hops = 3 if hop_mode != "segment" and int(max_hops or 3) < 3 else no_update
            return {"display": "block"}, True, no_update, no_update, next_hops
        if trig == "path-via-remove-btn":
            return {"display": "none"}, False, None, "ordered", no_update
        raise PreventUpdate

    @app.callback(
        Output("path-source-select", "value", allow_duplicate=True),
        Output("path-target-select", "value", allow_duplicate=True),
        Output("path-source-select", "options", allow_duplicate=True),
        Output("path-target-select", "options", allow_duplicate=True),
        Input("path-swap-btn", "n_clicks"),
        State("path-source-select", "value"),
        State("path-target-select", "value"),
        State("path-source-select", "options"),
        State("path-target-select", "options"),
        prevent_initial_call=True,
    )
    def swap_endpoints(_n, src, tgt, src_opts, tgt_opts):
        if not src and not tgt:
            return no_update, no_update, no_update, no_update
        merged = list(src_opts or [])
        seen = {o["value"] for o in merged}
        for o in (tgt_opts or []):
            if o["value"] not in seen:
                merged.append(o)
                seen.add(o["value"])
        return tgt, src, merged, merged

    @app.callback(
        Output("path-source-select", "value", allow_duplicate=True),
        Output("path-target-select", "value", allow_duplicate=True),
        Output("path-via-filter", "value", allow_duplicate=True),
        Output("path-via-filter-2", "value", allow_duplicate=True),
        Output("path-via2-container", "style", allow_duplicate=True),
        Output("path-via-add-btn", "disabled", allow_duplicate=True),
        Output("path-via-order", "value", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("graph-layout", "value", allow_duplicate=True),
        Output("path-keep-btn", "disabled", allow_duplicate=True),
        Output("path-keep-btn", "style", allow_duplicate=True),
        Output("path-keep-btn", "color", allow_duplicate=True),
        Output("path-keep-btn", "children", allow_duplicate=True),
        Input("path-clear-btn", "n_clicks"),
        State("cy", "elements"),
        State("expand-node-history", "data"),
        State("graph-layout", "value"),
        prevent_initial_call=True,
    )
    def clear_path_search(_n, elements, history, layout_name):
        next_els, kept_hist, dn, de = revert_ephemeral_path_search(elements, history)
        hist_changed = kept_hist != list(history or [])
        status = (
            f"↩️ Restored prior network (removed {dn} temporary node(s), {de} edge(s))."
            if (dn or de)
            else ""
        )
        restored_layout = (
            {"name": "preset", "fit": False, "animate": False}
            if next_els is not None
            else no_update
        )
        next_layout_val = "fcose" if layout_name == "pathway_lr" else no_update
        return (
            None,
            None,
            None,
            None,
            {"display": "none"},
            False,
            "ordered",
            status,
            [],
            next_els if next_els is not None else no_update,
            restored_layout,
            kept_hist if (next_els is not None or hist_changed) else no_update,
            next_layout_val,
            True,
            {"display": "none"},
            "outline-success",
            [html.I(className="bi bi-pin-angle me-1"), "Pin"],
        )

    @app.callback(
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("path-keep-btn", "disabled", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Output("path-keep-btn", "style", allow_duplicate=True),
        Output("path-keep-btn", "color", allow_duplicate=True),
        Output("path-keep-btn", "children", allow_duplicate=True),
        Input("path-keep-btn", "n_clicks"),
        State("expand-node-history", "data"),
        State("path-search-status", "children"),
        prevent_initial_call=True,
    )
    def pin_path_search(_n, history, cur_status):
        if not any(isinstance(h, dict) and h.get("ephemeral_path_search") is True for h in (history or [])):
            raise PreventUpdate
        pinned_nodes, pinned_edges = pinned_items(history)
        updated_hist, _ = pin_ephemeral_path_search(history)
        base_children = list(cur_status) if isinstance(cur_status, list) else ([cur_status] if cur_status else [])
        base_children.append(pin_summary(pinned_nodes, pinned_edges))
        return (
            updated_hist,
            True,
            base_children,
            {"display": "inline-flex", "alignItems": "center"},
            "success",
            [html.I(className="bi bi-check-lg me-1"), "Pinned"],
        )

    @app.callback(
        Output("path-strict-direction", "value"),
        Output("path-exclude-generic", "value"),
        Output("path-max-hops", "value", allow_duplicate=True),
        Output("path-rank-mode", "value"),
        Output("path-mode-explore-btn", "outline"),
        Output("path-mode-verify-btn", "outline"),
        Input("path-mode-explore-btn", "n_clicks"),
        Input("path-mode-verify-btn", "n_clicks"),
        prevent_initial_call=True,
    )
    def apply_path_mode_preset(_explore_clicks, _verify_clicks):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        resolved = resolve_path_mode_preset(trig)
        if resolved is None:
            raise PreventUpdate
        return resolved

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("graph-layout", "value", allow_duplicate=True),
        Output("path-keep-btn", "disabled", allow_duplicate=True),
        Output("path-keep-btn", "style", allow_duplicate=True),
        Output("path-keep-btn", "color", allow_duplicate=True),
        Output("path-keep-btn", "children", allow_duplicate=True),
        Input("path-find-btn", "n_clicks"),
        Input("path-max-hops", "value"),
        Input("path-hop-mode", "value"),
        Input("path-strict-direction", "value"),
        Input("path-exclude-generic", "value"),
        Input("path-rank-mode", "value"),
        Input("path-via-order", "value"),
        State("path-source-select", "value"),
        State("path-target-select", "value"),
        State("path-via-filter", "value"),
        State("path-via-filter-2", "value"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        State("expand-node-history", "data"),
        prevent_initial_call=True,
    )
    def run_directional_path_search(
        _n,
        max_hops,
        hop_mode,
        strict_direction,
        exclude_generic,
        rank_mode,
        via_order,
        source,
        target,
        via_filter,
        via_filter_2,
        elements,
        session_data,
        layout_name,
        repulsion,
        history,
    ):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        active_vias = _normalize_via_filters(via_filters=[via_filter, via_filter_2])
        if trig == "path-via-order" and len(active_vias) < 2:
            raise PreventUpdate
        if not source or source == "__noop__" or not target or target == "__noop__":
            if trig != "path-find-btn":
                raise PreventUpdate
            return (no_update, no_update, "⚠️ Please select both Start (A) and End (B).") + (no_update,) * 7

        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError) as e:
            return (no_update, no_update, f"Graph unavailable: {e}") + (no_update,) * 7

        sources, src_label = resolve_endpoint_nodes(G, source)
        targets, tgt_label = resolve_endpoint_nodes(G, target)
        if source == target and len(sources) < 2:
            return (no_update, no_update, "⚠️ Start node (A) and End node (B) must be different.") + (no_update,) * 7
        if not sources or not targets:
            return (no_update, no_update, "⚠️ No matching non-generic nodes found for the selected Start/End.") + (no_update,) * 7

        hops = int(max_hops or 3)
        per_segment = hop_mode == "segment" and bool(active_vias)
        if not per_segment and len(active_vias) >= 2 and hops < len(active_vias) + 1:
            return (
                no_update,
                no_update,
                f"⚠️ Passing through {len(active_vias)} Via filters requires at least {len(active_vias) + 1} hops "
                f"(currently {hops} hops). Please increase Max hops.",
            ) + (no_update,) * 7

        strict = bool(strict_direction) if strict_direction is not None else True
        exclude_generic = exclude_generic is not False
        via_ordered = via_order != "any"
        via_displays = [_format_via_display(G, v) for v in active_vias]
        if not via_displays:
            via_note = ""
        elif len(via_displays) == 1:
            via_note = f' via "{via_displays[0]}"'
        elif via_ordered:
            via_note = f' via "{via_displays[0]}" → "{via_displays[1]}"'
        else:
            via_note = f' via "{via_displays[0]}" & "{via_displays[1]}" (any order)'

        r_mode = rank_mode or "balanced"
        is_group_query = len(sources) > 1 or len(targets) > 1

        coverage = {}
        alternatives = {}
        suggestions = []
        exploration = []
        supplemental, corpus_warning = None, ""
        if strict and r_mode in ("balanced", "question") and G.graph.get("edge_method") == "co-occurrence":
            supplemental, corpus_warning = configured_corpus()
        found = find_multi_endpoint_paths(
            G,
            sources,
            targets,
            alternatives=alternatives,
            suggestions=suggestions,
            exploration=exploration,
            supplemental=supplemental,
            max_hops=hops,
            per_segment=per_segment,
            strict_direction=strict,
            top_k=MAX_RESULT_PATHS,
            via_filters=active_vias,
            via_ordered=via_ordered,
            exclude_generic=exclude_generic,
            rank_mode=r_mode,
            coverage=coverage,
        )
        report = coverage_text(coverage, hops)
        if corpus_warning:
            report += " " + corpus_warning
        if supplemental:
            count = coverage.get("supplemental_used", 0)
            report += f" {count} exploratory paths have additional endpoint PMIDs outside the session."
        if not found:
            hint = ""
            if strict:
                relaxed = find_multi_endpoint_paths(
                    G,
                    sources,
                    targets,
                    max_hops=hops,
                    per_segment=per_segment,
                    strict_direction=False,
                    top_k=1,
                    via_filters=active_vias,
                    via_ordered=via_ordered,
                    exclude_generic=exclude_generic,
                    rank_mode=r_mode,
                )
                if relaxed:
                    hint = "Undirected/reverse paths exist — try turning off 'Follow arrows', switching to Explore, or swapping A ↔ B."
            if not hint and len(active_vias) >= 2 and via_ordered:
                reordered = find_multi_endpoint_paths(
                    G,
                    sources,
                    targets,
                    max_hops=hops,
                    per_segment=per_segment,
                    strict_direction=strict,
                    top_k=1,
                    via_filters=active_vias,
                    via_ordered=False,
                    exclude_generic=exclude_generic,
                    rank_mode=r_mode,
                )
                if reordered:
                    hint = "Paths exist in the reverse Via order — try switching Via order to 'Any order'."
            if not hint and exclude_generic and coverage["generic_skipped"]:
                hint = "Try turning off 'Exclude generic intermediates' (or switch to Explore) to allow broad terms."
            no_paths_msg = format_no_paths_message(
                src_label,
                tgt_label,
                hops,
                via_note=via_note,
                per_segment=per_segment,
                tip=hint,
                generic_skipped=coverage.get("generic_skipped", 0),
                exclude_generic=exclude_generic,
                report=report,
            )
            cleaned, kept, _, _ = revert_ephemeral_path_search(elements, history)
            return (
                cleaned if cleaned is not None else no_update,
                {"name": "preset", "fit": False, "animate": False} if cleaned is not None else no_update,
                no_paths_msg,
                kept if kept != list(history or []) else no_update,
                [],
                no_update,
                True,
                {"display": "none"},
                "outline-success",
                [html.I(className="bi bi-pin-angle me-1"), "Pin"],
            )

        raw_paths = [r["path"] for r in found]
        all_paths = {f"dir_{i}": p for i, p in enumerate(raw_paths)}

        # Replace any prior unpinned temporary Path Finder nodes before adding the new set.
        cleaned_els, cleaned_hist, _, _ = revert_ephemeral_path_search(elements, history)
        base_elements = cleaned_els if cleaned_els is not None else (elements or [])
        elements_changed = cleaned_els is not None
        hist_changed = cleaned_hist != list(history or [])

        shown_ids = {
            str(el["data"]["raw_node_id"]): el["data"]["id"]
            for el in base_elements
            if "raw_node_id" in el.get("data", {})
        }
        raw_by_id = {v: k for k, v in shown_ids.items()}
        shown_pairs = {
            frozenset((str(raw_by_id.get(el["data"]["source"])), str(raw_by_id.get(el["data"]["target"]))))
            for el in base_elements
            if "source" in el.get("data", {})
        }
        shown_positions = _extract_shown_positions(base_elements)
        new_elements, new_nodes = build_path_elements(
            G, all_paths, shown_ids, shown_pairs, existing_positions=shown_positions
        )
        new_nodes_count = len(new_nodes)
        new_edges_count = sum(1 for el in new_elements if "source" in el.get("data", {}))

        next_history = cleaned_hist
        if new_elements:
            next_history = (cleaned_hist + [{
                "label": f"{src_label} → {tgt_label}",
                "nodes": [el["data"]["id"] for el in new_elements if "source" not in el["data"]],
                "edges": [el["data"]["id"] for el in new_elements if "source" in el["data"]],
                # Names for the Pin summary (ids alone mean nothing to the user).
                "node_labels": _node_labels(new_elements),
                "edge_labels": _edge_labels(new_elements, base_elements + new_elements),
                "ephemeral_path_search": True,
                "pre_positions": _snapshot_cy_positions(base_elements),
            }])[-MAX_EXPAND_HISTORY:]
            elements_changed = True
            hist_changed = True

        all_elements = base_elements + new_elements
        for el in new_elements:
            d = el.get("data", {})
            if "raw_node_id" in d and "id" in d:
                shown_ids[str(d["raw_node_id"])] = d["id"]

        # Preserve existing network topology on append (Place new nodes near neighbors).
        layout = {"name": "preset", "fit": False, "animate": False} if new_nodes_count > 0 else no_update

        highlight_paths, pills_div = _build_highlight_paths_and_pills(
            G, raw_paths, all_elements, shown_ids, all_active=True,
            path_evidence={tuple(r["path"]): r for r in found},
        )
        finder_run = str(time.time_ns())
        for item in highlight_paths:
            if isinstance(item, dict):
                item["auto_arrange_lr"] = True
                # Reapply the flow even if a repeat search or filter change returns identical paths.
                item["finder_click"] = finder_run
        pure_count = sum(1 for r in found if r["all_forward"])
        hop_counts: dict[int, int] = {}
        for r in found:
            h = int(r.get("hop_count") or len(r["path"]) - 1)
            hop_counts[h] = hop_counts.get(h, 0) + 1
        hop_breakdown = ", ".join(f"{h}-hop: {hop_counts[h]}" for h in sorted(hop_counts))
        mode_tag = "arrow-respecting" if strict else "direction-relaxed"
        has_temp = bool(new_elements)
        if new_nodes_count > 0:
            added_note = f" · +{new_nodes_count} temp node(s), +{new_edges_count} edge(s) (click Pin to keep after Clear)"
        elif new_edges_count > 0:
            added_note = f" · +{new_edges_count} temp edge(s) (click Pin to keep after Clear)"
        else:
            added_note = " · (all nodes already in view)"
        ep_note = ""
        if is_group_query:
            n_hits_s = len({p[0] for p in raw_paths})
            n_hits_t = len({p[-1] for p in raw_paths})
            ep_note = f" ({n_hits_s} start(s) → {n_hits_t} end(s) in top results)"
        mech_count = sum(1 for r in found if not r.get("concept_nodes"))
        summary = (
            f"✓ Found {len(found)} {mode_tag} path(s){via_note} ({pure_count} strictly forward; "
            f"{mech_count} molecular-only, listed first; {hop_breakdown}) "
            f"from {src_label} → {tgt_label}{ep_note}{added_note}:"
        )
        status_children = [html.Div(summary, className="fw-semibold"),
                           html.Div(report, className="small mt-1")]
        if r_mode == "question":
            status_children.append(html.Details([
                html.Summary("How are paths ranked?"),
                html.P("Among retained paths, compare evidence tier, distinct question terms in intermediate "
                       "names or aliases, then additional terms in linked titles. Endpoint terms are excluded. "
                       "Ties use forward quote coverage, direction, sign or no-effect warnings, a shared quoted PMID "
                       "across steps, then Balanced order. Matching is lexical. No match is required."),
                html.Small("Evidence applies to individual steps. Even a shared paper may not test the whole path."),
            ], className="small mt-1"))
        status_children.append(html.Details([
            html.Summary("Search by hop count"),
            *[html.Div(
                f"{d['hops']} hop(s) · {d['expanded']}/{d['budget']} expanded · "
                f"{d['skipped']} skipped · {d['completed']} completed · "
                f"{d['retained']} retained (limit {d['limit']})"
            ) for d in coverage["depths"]],
        ], className="small mt-1"))
        if pills_div is not None:
            status_children.append(pills_div)
        if suggestions:
            _, extra_pills = _build_highlight_paths_and_pills(
                G, [item["path"] for item in suggestions], all_elements, shown_ids,
                all_active=False, include_all=False,
                path_evidence={tuple(item["path"]): item for item in suggestions},
            )
            status_children.append(html.Div([
                html.Strong(f"Additional molecular candidates ({len(suggestions)})"),
                html.Div("Outside the top results. Paper counts refer to the indicated endpoint "
                         "and its neighbor. Co-mention does not establish regulation."),
                extra_pills,
            ], className="small border-top mt-2 pt-2"))
        if exploration:
            status_children.append(_exploration_panel(G, exploration, all_elements, shown_ids))
        if alternatives:
            status_children.append(_alternative_picker(G, alternatives))

        if has_temp:
            keep_style = {"display": "inline-flex", "alignItems": "center"}
            keep_label = f"Pin +{new_nodes_count}" if new_nodes_count > 0 else f"Pin +{new_edges_count}e"
            keep_children = [html.I(className="bi bi-pin-angle me-1"), keep_label]
        else:
            keep_style = {"display": "none"}
            keep_children = [html.I(className="bi bi-pin-angle me-1"), "Pin"]

        return (
            all_elements if elements_changed else no_update,
            layout,
            status_children,
            next_history if hist_changed else no_update,
            highlight_paths,
            "pathway_lr",
            not has_temp,
            keep_style,
            "outline-success",
            keep_children,
        )
