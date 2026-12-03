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

from dash import Input, Output, State, html, no_update

from netmedex.cytoscape_js import _extract_primary_relation
from netmedex.edge_direction import edge_source_node
from netmedex.relation_types import is_directional_relation
from webapp.callbacks.graph_update import get_layout_config
from webapp.callbacks.graph_utils import get_anchor_nodes, load_graph_cached
from webapp.callbacks.node_connect import (
    HUB_PENALTY,
    MAX_EXPAND_HISTORY,
    MAX_SEARCH_OPTIONS,
    NEVER_INTERMEDIATE_TYPES,
    _build_highlight_paths_and_pills,
    build_path_elements,
    search_nodes,
)
from webapp.utils import SessionPathError, resolve_session_savepath

MAX_DFS_EXPANSIONS = 15000
MAX_RESULT_PATHS = 10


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


def _matches_via_filter(G, node_id, via_filter: str) -> bool:
    """Check whether an intermediate node matches a user-supplied Via filter.

    Supports ``@Type`` (e.g. ``@Gene``, ``@Pathway``) or case-insensitive substring
    matching against node name, aliases, and ID. Recognizes ``mirna``/``microrna``
    as matching ``mir-`` / ``mirna`` / ``microrna`` symbols.
    """
    q = (via_filter or "").strip().lower()
    if not q:
        return True
    data = G.nodes[node_id]
    if q.startswith("@"):
        want_type = q[1:].strip()
        return str(data.get("type", "")).lower() == want_type

    haystacks = [
        str(data.get("name", "")).lower(),
        str(node_id).lower(),
        *(str(a).lower() for a in (data.get("aliases") or ()) if a),
    ]
    terms = [q]
    if q in {"mirna", "mirnas", "microrna", "micrornas"}:
        terms = ["mir-", "mirna", "microrna", "let-7"]
    elif q in {"lncrna", "lncrnas", "long non-coding rna", "long noncoding rna"}:
        terms = [
            "lnc", "linc", "malat1", "hotair", "neat1", "xist", "gas5",
            "meg3", "h19", "pvt1", "tug1", "snhg", "uca1", "crnde",
        ]
    elif q in {"circrna", "circrnas", "circular rna"}:
        terms = ["circ", "hsa_circ"]
    return any(t in h for h in haystacks for t in terms)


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
    """Find top-k ranked simple paths from ``source`` to ``target`` up to ``max_hops``.

    When ``strict_direction`` is True, edges whose directional relation points
    backwards (``v -> u``) are never traversed. Symmetric relations and
    co-mention edges are permitted with a mild cost penalty so pure forward
    causal chains always rank first.

    When ``via_filter`` is set, only multi-hop paths whose intermediate nodes
    contain at least one match for ``via_filter`` are returned.
    """
    if source not in G or target not in G or source == target:
        return []
    max_hops = max(1, min(int(max_hops or 3), 5))
    via_clean = (via_filter or "").strip()
    mode = rank_mode if rank_mode in ("balanced", "impact", "recent") else "balanced"
    expansion_budget = MAX_DFS_EXPANSIONS * 2 if via_clean else MAX_DFS_EXPANSIONS

    latest_year = 0
    if mode == "recent" and hasattr(G, "graph"):
        for m in (G.graph.get("pmid_metadata") or {}).values():
            if isinstance(m, dict):
                ym = re.search(r"(\d{4})", str(m.get("date") or ""))
                if ym:
                    latest_year = max(latest_year, int(ym.group(1)))

    # Pre-sort each node's neighbors by support/degree so bounded DFS explores
    # strong, specific biological links before generic hubs.
    def _ordered_neighbors(node):
        nbrs = []
        for v in G.neighbors(node):
            if v != target and G.nodes[v].get("type") in NEVER_INTERMEDIATE_TYPES:
                continue
            direction = _hop_direction(G, node, v)
            if strict_direction and direction == "backward":
                continue
            c = _hop_cost(
                G,
                node,
                v,
                direction,
                is_intermediate_v=(v != target),
                rank_mode=mode,
                latest_year=latest_year,
            )
            nbrs.append((c, v, direction))
        nbrs.sort(key=lambda item: item[0])
        return nbrs

    neighbor_cache: dict = {}
    results: list[dict] = []
    expansions = 0

    # Iterative DFS with path state: (current_node, path, total_cost, all_forward)
    stack: list[tuple] = [(source, [source], 0.0, True)]
    while stack and expansions < expansion_budget:
        u, path, cost, all_forward = stack.pop()
        depth = len(path) - 1
        if depth >= max_hops:
            continue
        expansions += 1
        if u not in neighbor_cache:
            neighbor_cache[u] = _ordered_neighbors(u)

        # Push in reverse order so lowest-cost neighbor is popped first
        next_steps = []
        for hop_c, v, direction in neighbor_cache[u]:
            if v in path:
                continue
            new_cost = cost + hop_c
            new_forward = all_forward and (direction == "forward")
            if v == target:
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
                next_steps.append((v, path + [v], new_cost, new_forward))

        for step in reversed(next_steps):
            stack.append(step)

    # Sort: pure forward causal chains first, then by lowest cost, then fewer hops
    results.sort(key=lambda r: (not r["all_forward"], r["cost"], r["hop_count"]))
    return results[:top_k]


def _default_node_options(G, shown_ids: set | None = None, limit: int = MAX_SEARCH_OPTIONS) -> list[dict]:
    """Top anchor + highest-degree nodes so dropdowns are immediately usable."""
    anchors = get_anchor_nodes(G)
    rows = []
    for n, d in G.nodes(data=True):
        if d.get("type") in NEVER_INTERMEDIATE_TYPES:
            continue
        name = str(d.get("name", n))
        ntype = str(d.get("type", ""))
        deg = G.degree(n)
        rows.append((0 if n in anchors else 1, -deg, name.lower(), n, name, ntype, deg))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    out = []
    for _, _, _, n, name, ntype, deg in rows[:limit]:
        in_view = " · [In View]" if (shown_ids and (n in shown_ids or str(n) in shown_ids)) else ""
        out.append({
            "label": f"{name}  ·  {ntype}  ·  {deg} links{in_view}",
            "value": n,
        })
    return out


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
    if not search_value or len(search_value.strip()) < 1:
        found = _default_node_options(G, shown_ids=shown_ids)
    else:
        found = search_nodes(G, search_value, shown_ids=shown_ids)
        if not found and len(search_value.strip()) == 1:
            q = search_value.strip().lower()
            found = [
                o for o in _default_node_options(G, shown_ids=shown_ids, limit=100)
                if q in o["label"].lower()
            ][:MAX_SEARCH_OPTIONS]

    if current_value and not any(o["value"] == current_value for o in found):
        kept = [o for o in (current_options or []) if o["value"] == current_value]
        if kept:
            found = kept + found
        elif current_value in G:
            d = G.nodes[current_value]
            found = [{
                "label": f"{d.get('name', current_value)}  ·  {d.get('type', '')}  ·  {G.degree(current_value)} links",
                "value": current_value,
            }] + found
    return found


def callbacks(app):
    # Populate initial dropdown options whenever a graph session loads or page refreshes
    @app.callback(
        Output("path-source-select", "options", allow_duplicate=True),
        Output("path-target-select", "options", allow_duplicate=True),
        Output("path-source-select", "value", allow_duplicate=True),
        Output("path-target-select", "value", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Input("current-session-path", "data"),
        State("cy", "elements"),
        prevent_initial_call="initial_duplicate",
    )
    def init_path_dropdowns(session_data, elements):
        if not session_data:
            return [], [], None, None, ""
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return no_update, no_update, no_update, no_update, no_update
        shown_ids = {
            str(el["data"].get("raw_node_id", ""))
            for el in (elements or [])
            if "raw_node_id" in el.get("data", {})
        }
        opts = _default_node_options(G, shown_ids=shown_ids)
        return opts, opts, None, None, ""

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
        Input("path-clear-btn", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_path_search(_n):
        return None, None, "", "", []

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("path-search-status", "children", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("graph-layout", "value", allow_duplicate=True),
        Input("path-find-btn", "n_clicks"),
        State("path-source-select", "value"),
        State("path-target-select", "value"),
        State("path-via-filter", "value"),
        State("path-max-hops", "value"),
        State("path-strict-direction", "value"),
        State("path-rank-mode", "value"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        State("expand-node-history", "data"),
        prevent_initial_call=True,
    )
    def run_directional_path_search(
        _n,
        source,
        target,
        via_filter,
        max_hops,
        strict_direction,
        rank_mode,
        elements,
        session_data,
        layout_name,
        repulsion,
        history,
    ):
        if not source or not target:
            return no_update, no_update, "⚠️ Please select both Start node (A) and End node (B).", no_update, no_update, no_update
        if source == target:
            return no_update, no_update, "⚠️ Start node (A) and End node (B) must be different.", no_update, no_update, no_update

        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError) as e:
            return no_update, no_update, f"Graph unavailable: {e}", no_update, no_update, no_update

        hops = int(max_hops or 3)
        strict = bool(strict_direction) if strict_direction is not None else True
        via_clean = (via_filter or "").strip()
        r_mode = rank_mode or "balanced"
        name = lambda n: str(G.nodes[n].get("name", n)) if n in G else str(n)  # noqa: E731

        found = find_directional_paths(
            G,
            source,
            target,
            max_hops=hops,
            strict_direction=strict,
            top_k=MAX_RESULT_PATHS,
            via_filter=via_clean,
            rank_mode=r_mode,
        )
        if not found:
            hint = ""
            if strict:
                relaxed = find_directional_paths(
                    G,
                    source,
                    target,
                    max_hops=hops,
                    strict_direction=False,
                    top_k=1,
                    via_filter=via_clean,
                    rank_mode=r_mode,
                )
                if relaxed:
                    hint = " (Tip: undirected/reverse paths exist — try turning off 'Follow arrows' or swapping A ↔ B.)"
            via_note = f' via "{via_clean}"' if via_clean else ""
            return (
                no_update,
                no_update,
                f"No paths found{via_note} from {name(source)} → {name(target)} within {hops} hops.{hint}",
                no_update,
                [],
                no_update,
            )

        raw_paths = [r["path"] for r in found]
        all_paths = {f"dir_{i}": p for i, p in enumerate(raw_paths)}

        elements = elements or []
        shown_ids = {
            str(el["data"]["raw_node_id"]): el["data"]["id"]
            for el in elements
            if "raw_node_id" in el.get("data", {})
        }
        raw_by_id = {v: k for k, v in shown_ids.items()}
        shown_pairs = {
            frozenset((str(raw_by_id.get(el["data"]["source"])), str(raw_by_id.get(el["data"]["target"]))))
            for el in elements
            if "source" in el.get("data", {})
        }
        new_elements, new_nodes = build_path_elements(G, all_paths, shown_ids, shown_pairs)
        new_nodes_count = len(new_nodes)
        new_edges_count = sum(1 for el in new_elements if "source" in el.get("data", {}))

        if new_elements:
            history = ((history or []) + [{
                "label": f"{name(source)} → {name(target)}",
                "nodes": [el["data"]["id"] for el in new_elements if "source" not in el["data"]],
                "edges": [el["data"]["id"] for el in new_elements if "source" in el["data"]],
            }])[-MAX_EXPAND_HISTORY:]

        all_elements = elements + new_elements
        for el in new_elements:
            d = el.get("data", {})
            if "raw_node_id" in d and "id" in d:
                shown_ids[str(d["raw_node_id"])] = d["id"]

        layout = no_update
        if new_elements:
            n_nodes = sum(1 for el in all_elements if "source" not in el.get("data", {}))
            layout = get_layout_config(layout_name or "fcose", repulsion, node_count=n_nodes)
            if layout.get("name") != "preset":
                layout = {**layout, "randomize": False, "animate": True, "_run": time.time()}

        highlight_paths, pills_div = _build_highlight_paths_and_pills(
            G, raw_paths, all_elements, shown_ids, all_active=True
        )
        pure_count = sum(1 for r in found if r["all_forward"])
        mode_tag = "directed" if strict else "undirected"
        added_note = (
            f" · added {new_nodes_count} node(s), {new_edges_count} edge(s)"
            if (new_nodes_count or new_edges_count)
            else ""
        )
        via_note = f' via "{via_clean}"' if via_clean else ""
        summary = (
            f"✓ Found {len(found)} {mode_tag} path(s){via_note} ({pure_count} strictly forward) "
            f"from {name(source)} → {name(target)}{added_note}:"
        )
        status_children = [html.Div(summary, className="fw-semibold")]
        if pills_div is not None:
            status_children.append(pills_div)

        return (
            all_elements if new_elements else no_update,
            layout,
            status_children,
            history if new_elements else no_update,
            highlight_paths,
            "pathway_lr",
        )
