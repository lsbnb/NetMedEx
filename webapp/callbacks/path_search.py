"""Directional multi-hop path search (A -> B) in the Graph tab.

Allows researchers to explicitly specify a Start node (A) and an End node (B),
choose a hop limit (2-4 hops) and whether to strictly follow directional relation
arrows, and discover ranked multi-hop paths across the full session graph.
Missing nodes/edges are added to the Cytoscape canvas and highlighted via the
shared ``twohop-highlight-paths`` / ``.path-focus-btn`` spotlight mechanism.
"""
from __future__ import annotations

import math
import re
import time

from dash import Input, Output, State, callback_context, html, no_update
from dash.exceptions import PreventUpdate

from netmedex.cytoscape_js import _extract_primary_relation
from netmedex.edge_direction import edge_source_node
from netmedex.question_focus import is_generic_node
from netmedex.relation_types import is_directional_relation
from netmedex.utils import is_lncrna_node, is_mirna_node, is_snp_node
from webapp.callbacks.graph_update import get_layout_config
from webapp.callbacks.graph_utils import get_anchor_nodes, load_graph_cached
from webapp.callbacks.node_connect import (
    HUB_PENALTY,
    MAX_EXPAND_HISTORY,
    MAX_SEARCH_OPTIONS,
    NEVER_INTERMEDIATE_TYPES,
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
MAX_GROUP_ENDPOINTS = 60
_GROUP_FAMILY_TERMS = {
    "mirna", "mirnas", "microrna", "micrornas",
    "lncrna", "lncrnas",
    "circrna", "circrnas",
    "snp", "snps",
}


def _hop_direction(G, u, v) -> str:
    """Return 'forward' (u -> v), 'backward' (v -> u), or 'undirected'."""
    data = G.edges[u, v]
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
    total_cites = 0
    max_yr = 0
    for p in pmids:
        m = meta_all.get(p) or meta_all.get(str(p))
        if not isinstance(m, dict):
            continue
        c = m.get("citation_count")
        if isinstance(c, (int, float)) and c > 0:
            total_cites += int(c)
        ym = re.search(r"(\d{4})", str(m.get("date") or ""))
        if ym:
            yr = int(ym.group(1))
            if yr > max_yr:
                max_yr = yr
    return total_cites, max_yr


def _hop_cost(
    G,
    u,
    v,
    direction: str,
    is_intermediate_v: bool,
    rank_mode: str = "balanced",
    latest_year: int = 0,
) -> float:
    """Lower is better: rewards paper support & forward direction, penalizes hubs.

    ``rank_mode`` adjusts preference:
    - ``"balanced"``: standard support + direction + hub penalty
    - ``"impact"``: strongly favors high-citation edges
    - ``"recent"``: strongly favors recently published edges
    """
    data = G.edges[u, v]
    support = len(data.get("relations") or {}) or 1
    cost = 1.0 + 1.0 / support
    if direction == "forward":
        cost -= 0.25
    elif direction == "undirected":
        cost += 0.20
    else:  # backward (only reached when strict_direction=False)
        cost += 0.75
    if is_intermediate_v:
        cost += HUB_PENALTY * math.log1p(G.degree(v))

    # Evidence consensus weighting: reward Original Research / Clinical Study support
    # and mildly penalize Review-Only edges so experimental consensus ranks higher.
    pmid_meta = (G.graph.get("pmid_metadata") or {}) if hasattr(G, "graph") else {}
    if pmid_meta:
        edge_pmids = set(str(p) for p in (data.get("relations") or {})) | set(
            str(p) for p in (data.get("pmids") or [])
        )
        orig_cnt = 0
        rev_cnt = 0
        for p in edge_pmids:
            m = pmid_meta.get(p)
            if not isinstance(m, dict):
                continue
            if m.get("is_review") is True or str(m.get("study_category") or "").lower() == "review":
                rev_cnt += 1
            elif m.get("study_category"):
                orig_cnt += 1
        if orig_cnt >= 2:
            cost -= 0.18
        elif orig_cnt == 1:
            cost -= 0.08
        elif rev_cnt > 0:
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
        if d.get("type") not in NEVER_INTERMEDIATE_TYPES
        and not is_generic_node(d, n)
        and _node_matches_group_expr(d, n, raw)
    ]
    matched.sort(key=lambda n: (-G.degree(n), str(n)))
    return matched[:MAX_GROUP_ENDPOINTS]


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


def find_multi_endpoint_paths(
    G,
    sources: list | set,
    targets: list | set,
    max_hops: int = 3,
    strict_direction: bool = True,
    top_k: int = MAX_RESULT_PATHS,
    via_filter: str | None = None,
    rank_mode: str = "balanced",
) -> list[dict]:
    """Find top-k ranked simple paths from any node in ``sources`` to any node in ``targets``.

    Uses a single-pass multi-source/multi-target layered frontier so group queries
    (e.g. ``@gene:mi -> hepatocellular carcinoma``) execute in milliseconds without
    $|S| \\times |T|$ blowup, while preventing group-to-group intermediate hopping.
    """
    source_list = [s for s in sources if s in G]
    target_set = {t for t in targets if t in G}
    source_set = set(source_list)
    if not source_list or not target_set or (len(source_set) == 1 and source_set == target_set):
        return []

    max_hops = max(1, min(int(max_hops or 3), 5))
    via_clean = (via_filter or "").strip()
    mode = rank_mode if rank_mode in ("balanced", "impact", "recent") else "balanced"
    is_multi = len(source_set) > 1 or len(target_set) > 1
    expansion_budget = MAX_DFS_EXPANSIONS * 2 if (via_clean or is_multi) else MAX_DFS_EXPANSIONS

    latest_year = 0
    if mode == "recent" and hasattr(G, "graph"):
        for m in (G.graph.get("pmid_metadata") or {}).values():
            if isinstance(m, dict):
                ym = re.search(r"(\d{4})", str(m.get("date") or ""))
                if ym:
                    latest_year = max(latest_year, int(ym.group(1)))

    # Pre-sort each node's neighbors by support/degree so bounded frontier explores
    # strong, specific biological links before generic hubs.
    def _ordered_neighbors(node):
        nbrs = []
        for v in G.neighbors(node):
            is_tgt = v in target_set
            if not is_tgt:
                if G.nodes[v].get("type") in NEVER_INTERMEDIATE_TYPES:
                    continue
                if is_generic_node(G.nodes[v], v) and not (
                    via_clean and _matches_via_filter(G, v, via_clean)
                ):
                    continue
            direction = _hop_direction(G, node, v)
            if strict_direction and direction == "backward":
                continue
            c = _hop_cost(
                G,
                node,
                v,
                direction,
                is_intermediate_v=(not is_tgt),
                rank_mode=mode,
                latest_year=latest_year,
            )
            nbrs.append((c, v, direction))
        nbrs.sort(key=lambda item: item[0])
        return nbrs

    neighbor_cache: dict = {}
    results: list[dict] = []

    def _neighbors(u):
        if u not in neighbor_cache:
            neighbor_cache[u] = _ordered_neighbors(u)
        return neighbor_cache[u]

    # Explore hop-by-hop (depth 0 .. max_hops-1) so deeper hop limits (2..5)
    # systematically search longer chains in one pass across all group endpoints.
    per_depth_budget = max(500, expansion_budget // max_hops)
    frontier: list[tuple] = [(s, [s], 0.0, True) for s in source_list]

    for depth in range(max_hops):
        if not frontier:
            break
        frontier.sort(key=lambda st: (not st[3], st[2]))
        next_frontier: list[tuple] = []
        expansions = 0
        for u, path, cost, all_forward in frontier:
            if expansions >= per_depth_budget:
                break
            expansions += 1
            for hop_c, v, direction in _neighbors(u):
                if v in path:
                    continue
                new_cost = cost + hop_c
                new_forward = all_forward and (direction == "forward")
                if v in target_set and v != path[0]:
                    full_path = path + [v]
                    if via_clean:
                        mids = full_path[1:-1]
                        if not mids or not any(_matches_via_filter(G, m, via_clean) for m in mids):
                            continue
                    results.append({
                        "path": full_path,
                        "cost": new_cost,
                        "all_forward": new_forward,
                        "hop_count": depth + 1,
                    })
                elif depth + 1 < max_hops:
                    # Never hop through another group endpoint (e.g. miR-A -> miR-B -> HCC).
                    if v in target_set or (len(source_set) > 1 and v in source_set):
                        continue
                    next_frontier.append((v, path + [v], new_cost, new_forward))
        frontier = next_frontier

    return _select_diverse_hops(results, max_hops=max_hops, top_k=top_k, is_multi=is_multi)


def find_directional_paths(
    G,
    source,
    target,
    max_hops: int = 3,
    strict_direction: bool = True,
    top_k: int = MAX_RESULT_PATHS,
    via_filter: str | None = None,
    rank_mode: str = "balanced",
) -> list[dict]:
    """Find top-k ranked simple paths from ``source`` to ``target`` up to ``max_hops``."""
    return find_multi_endpoint_paths(
        G,
        [source],
        [target],
        max_hops=max_hops,
        strict_direction=strict_direction,
        top_k=top_k,
        via_filter=via_filter,
        rank_mode=rank_mode,
    )


def _select_diverse_hops(
    results: list[dict], *, max_hops: int, top_k: int, is_multi: bool = False
) -> list[dict]:
    """Select top-k paths while ensuring longer hops and multi-start diversity.

    For single endpoints with ``max_hops >= 3``, guarantees 3..max_hops representation.
    For multi-endpoint groups, prevents 1-hop links and a single high-degree source from
    monopolizing all slots when ``max_hops >= 2``.
    """
    if not results:
        return []
    if len(results) <= top_k or (not is_multi and max_hops <= 2):
        ordered = sorted(results, key=lambda r: (not r["all_forward"], r["cost"], r["hop_count"]))
        return ordered[:top_k]

    by_hop: dict[int, list[dict]] = {}
    for r in results:
        by_hop.setdefault(int(r["hop_count"]), []).append(r)
    for h, bucket in by_hop.items():
        bucket.sort(key=lambda r: (not r["all_forward"], r["cost"] / max(h, 1), r["cost"]))

    min_reserved_hop = 2 if is_multi else 3
    longer_hops = [h for h in range(max_hops, min_reserved_hop - 1, -1) if by_hop.get(h)]
    if not longer_hops:
        ordered = sorted(results, key=lambda r: (not r["all_forward"], r["cost"], r["hop_count"]))
        return ordered[:top_k]

    chosen: list[dict] = []
    chosen_keys: set[tuple] = set()
    src_counts: dict = {}
    max_per_source = 2 if is_multi else top_k
    longer_quota = max(5, top_k // 2) if is_multi else max(4, top_k // 2)

    def _can_pick(item: dict, *, enforce_src_cap: bool) -> bool:
        pk = tuple(item["path"])
        if pk in chosen_keys:
            return False
        if enforce_src_cap and src_counts.get(item["path"][0], 0) >= max_per_source:
            return False
        return True

    def _record(item: dict) -> None:
        chosen_keys.add(tuple(item["path"]))
        chosen.append(item)
        src = item["path"][0]
        src_counts[src] = src_counts.get(src, 0) + 1

    def _take(bucket: list[dict], limit: int, *, enforce_src_cap: bool = False) -> int:
        taken = 0
        for item in bucket:
            if len(chosen) >= top_k or taken >= limit:
                break
            if not _can_pick(item, enforce_src_cap=enforce_src_cap):
                continue
            _record(item)
            taken += 1
        return taken

    # Guarantee at least 2 slots for the deepest requested hop length (if present)
    if max_hops in by_hop:
        _take(by_hop[max_hops], min(2, longer_quota), enforce_src_cap=is_multi)

    # Distribute remaining longer-hop quota round-robin across min_reserved_hop..max_hops
    cursors = {h: 0 for h in longer_hops}
    while len(chosen) < longer_quota:
        progressed = False
        for h in longer_hops:
            if len(chosen) >= longer_quota:
                break
            bucket = by_hop[h]
            while cursors[h] < len(bucket):
                cand = bucket[cursors[h]]
                cursors[h] += 1
                if _can_pick(cand, enforce_src_cap=is_multi):
                    _record(cand)
                    progressed = True
                    break
        if not progressed:
            break

    # Fill remaining slots with shorter paths first (respecting source cap for groups),
    # then relax the source cap so top_k is filled if fewer distinct sources exist.
    shorter = [r for h in sorted(h for h in by_hop if h < min_reserved_hop) for r in by_hop[h]]
    shorter.sort(key=lambda r: (not r["all_forward"], r["cost"], r["hop_count"]))
    _take(shorter, top_k - len(chosen), enforce_src_cap=is_multi)

    if len(chosen) < top_k:
        rest = sorted(results, key=lambda r: (not r["all_forward"], r["cost"], r["hop_count"]))
        _take(rest, top_k - len(chosen), enforce_src_cap=False)

    chosen.sort(key=lambda r: (not r["all_forward"], r["hop_count"], r["cost"]))
    return chosen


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
        if d.get("type") in NEVER_INTERMEDIATE_TYPES:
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
        if d.get("type") in NEVER_INTERMEDIATE_TYPES or is_generic_node(d, n):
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


def callbacks(app):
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
        Output("path-source-select", "value", allow_duplicate=True),
        Output("path-target-select", "value", allow_duplicate=True),
        Output("path-via-filter", "value", allow_duplicate=True),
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
            return [], [], [], None, None, None, "", True, {"display": "none"}, "outline-success", pin_default
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return (no_update,) * 11
        shown_ids = {
            str(el["data"].get("raw_node_id", ""))
            for el in (elements or [])
            if "raw_node_id" in el.get("data", {})
        }
        opts = _default_node_options(G, shown_ids=shown_ids)
        return opts, opts, opts, None, None, None, "", True, {"display": "none"}, "outline-success", pin_default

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
        Input("path-strict-direction", "value"),
        Input("path-rank-mode", "value"),
        State("path-source-select", "value"),
        State("path-target-select", "value"),
        State("path-via-filter", "value"),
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
        strict_direction,
        rank_mode,
        source,
        target,
        via_filter,
        elements,
        session_data,
        layout_name,
        repulsion,
        history,
    ):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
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
        strict = bool(strict_direction) if strict_direction is not None else True
        via_clean = "" if (not via_filter or via_filter == "__noop__") else str(via_filter).strip()
        if not via_clean:
            via_display = ""
        elif via_clean.startswith(GROUP_VALUE_PREFIX):
            via_display = via_clean[len(GROUP_VALUE_PREFIX) :].strip()
        elif via_clean in G:
            via_display = str(G.nodes[via_clean].get("name", via_clean))
        else:
            via_display = via_clean
        r_mode = rank_mode or "balanced"
        is_group_query = len(sources) > 1 or len(targets) > 1

        found = find_multi_endpoint_paths(
            G,
            sources,
            targets,
            max_hops=hops,
            strict_direction=strict,
            top_k=MAX_RESULT_PATHS,
            via_filter=via_clean,
            rank_mode=r_mode,
        )
        if not found:
            hint = ""
            if strict:
                relaxed = find_multi_endpoint_paths(
                    G,
                    sources,
                    targets,
                    max_hops=hops,
                    strict_direction=False,
                    top_k=1,
                    via_filter=via_clean,
                    rank_mode=r_mode,
                )
                if relaxed:
                    hint = " (Tip: undirected/reverse paths exist — try turning off 'Follow arrows' or swapping A ↔ B.)"
            via_note = f' via "{via_display}"' if via_display else ""
            return (
                no_update,
                no_update,
                f"No paths found{via_note} from {src_label} → {tgt_label} within {hops} hops.{hint}",
                no_update,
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
            G, raw_paths, all_elements, shown_ids, all_active=True
        )
        for item in highlight_paths:
            if isinstance(item, dict):
                item["auto_arrange_lr"] = True
        pure_count = sum(1 for r in found if r["all_forward"])
        hop_counts: dict[int, int] = {}
        for r in found:
            h = int(r.get("hop_count") or len(r["path"]) - 1)
            hop_counts[h] = hop_counts.get(h, 0) + 1
        hop_breakdown = ", ".join(f"{h}-hop: {hop_counts[h]}" for h in sorted(hop_counts))
        mode_tag = "directed" if strict else "undirected"
        has_temp = bool(new_elements)
        if new_nodes_count > 0:
            added_note = f" · +{new_nodes_count} temp node(s), +{new_edges_count} edge(s) (click Pin to keep after Clear)"
        elif new_edges_count > 0:
            added_note = f" · +{new_edges_count} temp edge(s) (click Pin to keep after Clear)"
        else:
            added_note = " · (all nodes already in view)"
        via_note = f' via "{via_display}"' if via_display else ""
        ep_note = ""
        if is_group_query:
            n_hits_s = len({p[0] for p in raw_paths})
            n_hits_t = len({p[-1] for p in raw_paths})
            ep_note = f" ({n_hits_s} start(s) → {n_hits_t} end(s) in top results)"
        summary = (
            f"✓ Found {len(found)} {mode_tag} path(s){via_note} ({pure_count} strictly forward; {hop_breakdown}) "
            f"from {src_label} → {tgt_label}{ep_note}{added_note}:"
        )
        status_children = [html.Div(summary, className="fw-semibold")]
        if pills_div is not None:
            status_children.append(pills_div)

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
