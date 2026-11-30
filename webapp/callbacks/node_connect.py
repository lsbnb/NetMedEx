"""Connect any entity of the full graph to the view's core (anchor) nodes.

For a large knowledge graph the view can start with only its core entities
(graph.graph["initial_view"] == "anchors"). A user then names an entity --
any of the full graph's nodes, not just those on screen -- and its best path
to each core node within a hop limit is added to the view. Path cost favours
fewer hops and edges backed by more papers, and penalises detours through
generic hubs (a two-hop link via "patient" or "inflammation" says little), so
the paths shown are the informative ones.
"""
from __future__ import annotations

import json
import math
import threading
import time

import networkx as nx
from dash import Input, Output, State, html, no_update

from netmedex.cytoscape_js import (
    _extract_primary_relation,
    create_cytoscape_edge,
    create_cytoscape_node,
)
from netmedex.edge_direction import edge_source_node
from netmedex.relation_types import get_relation_display_name, is_directional_relation
from netmedex.utils import generate_stable_id
from webapp.callbacks.graph_update import get_layout_config
from webapp.callbacks.graph_utils import get_anchor_nodes, load_graph_cached
from webapp.utils import SessionPathError, resolve_session_savepath

HUB_PENALTY = 0.25  # per intermediate node, times ln(1 + degree)
NEVER_INTERMEDIATE_TYPES = {"Species"}  # "patient", "mice", "human": not a mechanism
MAX_SEARCH_OPTIONS = 30
MAX_EXPAND_HISTORY = 20
MAX_BRIDGE_PATHS_PER_PAIR = 3

_search_index: dict[int, list[tuple[str, str, str, str, int]]] = {}


def _index(G) -> list[tuple[str, str, str, str, int]]:
    """(searchable lowercase text, node id, display name, type, degree) rows."""
    key = id(G)
    if key not in _search_index:
        rows = []
        for n, d in G.nodes(data=True):
            name = str(d.get("name", n))
            texts = {name.lower(), *(str(a).lower() for a in (d.get("aliases") or ()) if a)}
            for t in texts:
                rows.append((t, n, name, str(d.get("type", "")), G.degree(n)))
        _search_index.clear()  # one graph per server process in practice
        _search_index[key] = rows
    return _search_index[key]


def search_nodes(G, text: str, limit: int = MAX_SEARCH_OPTIONS, shown_ids: set | None = None):
    """Exact name/alias match first, then prefix, then substring; well-connected first."""
    q = (text or "").strip().lower()
    if len(q) < 2:
        return []
    best: dict[str, tuple] = {}
    for t, n, name, ntype, deg in _index(G):
        if q not in t:
            continue
        rank = 0 if t == q else 1 if t.startswith(q) else 2
        key = (rank, -deg)
        if n not in best or key < best[n][0]:
            best[n] = (key, name, ntype, deg)
    ordered = sorted(best.items(), key=lambda kv: kv[1][0])[:limit]
    # Same-named entities differ by id (e.g. human/mouse/rat miR-21 are separate
    # NCBI genes), so show the id to tell them apart.
    res = []
    for n, (_, name, ntype, deg) in ordered:
        in_view = " · [Already in View]" if (shown_ids and (n in shown_ids or str(n) in shown_ids)) else ""
        res.append({
            "label": f"{name}  ·  {ntype} {n.rsplit('_', 1)[0]}  ·  {deg} links{in_view}",
            "value": n,
        })
    return res


def _edge_cost(G, root):
    """Cost of an edge on a path grown from ``root`` (a core node)."""

    def cost(u, v, data):
        support = len(data.get("relations") or {}) or 1
        c = 1.0 + 1.0 / support
        for x in (u, v):
            if x == root:
                continue
            if G.nodes[x].get("type") in NEVER_INTERMEDIATE_TYPES:
                return None  # hide edge
            c += HUB_PENALTY * math.log1p(G.degree(x))
        return c

    return cost


_core_trees: dict[tuple, dict[str, dict[str, list]]] = {}
_core_trees_lock = threading.Lock()


def core_path_trees(G, anchors: set) -> dict[str, dict[str, list]]:
    """Best path from each core node to every other node, computed once per
    graph (one Dijkstra per core node, ~5 s each on a 180k-edge graph) so that
    connecting any entity afterwards is a lookup.

    Growing the path from the core node penalises the far endpoint too, but by
    the same amount for every path ending there, so the best path to it is
    unchanged."""
    key = (id(G), frozenset(anchors))
    with _core_trees_lock:
        if key not in _core_trees:
            _core_trees.clear()
            _core_trees[key] = {
                a: nx.single_source_dijkstra(G, a, weight=_edge_cost(G, a))[1] for a in anchors
            }
        return _core_trees[key]


def warm_core_paths(graph_path: str) -> None:
    """Precompute the core path trees in the background (called on preload)."""

    def run():
        G = load_graph_cached(graph_path)
        anchors = get_anchor_nodes(G)
        if anchors:
            core_path_trees(G, anchors)

    threading.Thread(target=run, daemon=True).start()


def best_paths_to_anchors(G, source: str, anchors: set, max_hops: int):
    """Best path from ``source`` to each anchor within ``max_hops`` hops."""
    trees = core_path_trees(G, anchors)
    found = {}
    for a in anchors:
        if a == source:
            continue
        path = trees[a].get(source)
        if path and len(path) - 1 <= max_hops:
            found[a] = list(reversed(path))
    return found


def find_bridge_paths(
    G,
    u,
    v,
    max_hops: int = 2,
    top_k: int = MAX_BRIDGE_PATHS_PER_PAIR,
) -> list[list]:
    """Find intermediate bridge paths between ``u`` and ``v`` even when directly connected.

    Standard Dijkstra/BFS short-circuits across a 1-hop direct edge ``(u, v)``.
    To uncover mediating mechanisms (``u -- B -- v``):
    1. Enumerate 2-hop common neighbors ``B in N(u) & N(v)`` (excluding generic
       ``NEVER_INTERMEDIATE_TYPES``) and rank by ``_edge_cost(G, u)`` so bridges
       backed by more papers and lower hub degree come first.
    2. If no 2-hop common neighbor exists and ``max_hops >= 3``, run Dijkstra
       with the direct edge ``(u, v)`` masked out to recover the best 3+-hop
       indirect bridge path within ``max_hops``.
    """
    if max_hops < 2 or u == v or u not in G or v not in G:
        return []

    edge_cost = _edge_cost(G, u)
    common_neighbors = (set(G.neighbors(u)) & set(G.neighbors(v))) - {u, v}
    scored_two_hop: list[tuple[float, str, list]] = []

    for b in common_neighbors:
        if G.nodes[b].get("type") in NEVER_INTERMEDIATE_TYPES:
            continue
        c1 = edge_cost(u, b, G.edges[u, b])
        c2 = edge_cost(b, v, G.edges[b, v])
        if c1 is None or c2 is None:
            continue
        scored_two_hop.append((c1 + c2, str(b), [u, b, v]))

    if scored_two_hop:
        scored_two_hop.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored_two_hop[: max(1, top_k)]]

    if max_hops >= 3:
        direct_pair = frozenset((u, v))

        def masked_cost(x, y, data):
            if frozenset((x, y)) == direct_pair:
                return None
            return edge_cost(x, y, data)

        try:
            _dist, path = nx.single_source_dijkstra(G, u, target=v, weight=masked_cost)
            if path and 3 <= len(path) <= max_hops + 1:
                return [list(path)]
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            pass

    return []


def build_path_elements(G, paths: dict, shown_ids: dict, shown_pairs: set):
    """Cytoscape elements for path nodes/edges not already on screen."""
    path_nodes = {n for p in paths.values() for n in p}
    new_nodes = [n for n in path_nodes if n not in shown_ids and str(n) not in shown_ids]
    H = G.subgraph(path_nodes | set(shown_ids)).copy()
    for n, data in H.nodes(data=True):
        data["_id"] = shown_ids.get(n) or shown_ids.get(str(n)) or generate_stable_id(f"node_{n}")
        if isinstance(data.get("name"), str):
            data["name"] = data["name"].lower()

    # Start new nodes between the core nodes they lead to; layout refines it.
    elements = []
    for i, n in enumerate(sorted(new_nodes, key=str)):
        angle = 2 * math.pi * i / max(len(new_nodes), 1)
        H.nodes[n]["pos"] = (150 * math.cos(angle), 150 * math.sin(angle))
        elements.append(create_cytoscape_node((n, H.nodes[n]), size=30, degree=G.degree(n)))

    added_pairs = set()
    for path in paths.values():
        for u, v in zip(path, path[1:]):  # noqa: B905 -- consecutive pairs; py3.9 has no strict=
            pair = frozenset((str(u), str(v)))
            if pair in shown_pairs or pair in added_pairs:
                continue
            added_pairs.add(pair)
            data = dict(H.edges[u, v])
            data["_id"] = generate_stable_id(f"edge_{u}_{v}")
            elements.append(create_cytoscape_edge((u, v, data), H, with_id=True))
    return elements, new_nodes


def hop_arrow(G, u, v) -> tuple[str, str]:
    """Arrow between consecutive path nodes as the canvas draws the edge, and a
    short description: "→" / "←" for a directional relation (u acts on v / v on
    u), "—" for symmetric relations and co-mention edges."""
    data = G.edges[u, v] if G.has_edge(u, v) else {}
    name = lambda n: str(G.nodes[n].get("name", n))  # noqa: E731
    relation, _ = _extract_primary_relation(data) if data.get("relations") else ("", 0.0)
    shown = get_relation_display_name(relation) if relation else "co-mentioned with"
    if relation and is_directional_relation(relation):
        src = edge_source_node(G, u, v, data)
        if src == u:
            return " → ", f"{name(u)} {shown} {name(v)}"
        if src == v:
            return " ← ", f"{name(v)} {shown} {name(u)}"
    return " — ", f"{name(u)} {shown} {name(v)}"


def chain_label(G, path) -> tuple[str, str]:
    """Path label with each hop's real direction, and its relations for a tooltip."""
    label, hops = str(G.nodes[path[0]].get("name", path[0])), []
    for u, v in zip(path, path[1:]):  # noqa: B905
        arrow, desc = hop_arrow(G, u, v)
        label += arrow + str(G.nodes[v].get("name", v))
        hops.append(desc)
    return label, "; ".join(hops)


def _build_highlight_paths_and_pills(G, raw_paths: list[list], all_elements: list[dict], shown_ids: dict,
                                    all_active: bool = True, bridge_addition: bool = False):
    """Build structured ``twohop-highlight-paths`` payloads and clickable ``.path-focus-btn`` pills."""
    cy_id_for = lambda n: (  # noqa: E731
        shown_ids.get(n) or shown_ids.get(str(n)) or generate_stable_id(f"node_{n}")
    )
    edge_id_by_cy_pair = {}
    for el in all_elements or []:
        d = el.get("data", {})
        if "source" in d and "target" in d and "id" in d:
            pair = frozenset((str(d["source"]), str(d["target"])))
            edge_id_by_cy_pair[pair] = d["id"]

    by_str = {str(n): n for bp in raw_paths for n in bp}
    highlight_paths = []
    seen_sigs = set()
    for bp in raw_paths:
        if len(bp) < 2:
            continue
        sig = tuple(str(n) for n in bp)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        cy_ids = [str(cy_id_for(n)) for n in bp]
        names = [str(G.nodes[n].get("name", n)) for n in bp]
        edge_ids = []
        for u_cy, v_cy in zip(cy_ids, cy_ids[1:]):  # noqa: B905
            eid = edge_id_by_cy_pair.get(frozenset((u_cy, v_cy)))
            if eid:
                edge_ids.append(eid)
        item = {
            "path": cy_ids,
            "names": names,
            "edge_ids": edge_ids,
            "hop_count": len(bp) - 1,
            # Graph ids: a pill whose nodes are not on the canvas asks the server
            # to add them (chat_path_show.py) instead of highlighting nothing.
            "raw": [str(n) for n in bp],
        }
        if bridge_addition:
            item["is_bridge_addition"] = True
            item["source"] = "edge_bridge"
        highlight_paths.append(item)

    extra_attrs = {"data-bridge-addition": "true"} if bridge_addition else {}
    pills = []
    if len(highlight_paths) > 1:
        pills.append(
            html.Button(
                [
                    html.I(className="bi bi-stars me-1 text-warning"),
                    f"Add All ({len(highlight_paths)}) Bridges" if bridge_addition else f"All ({len(highlight_paths)}) Paths",
                ],
                className="btn btn-warning btn-sm me-1 mb-1 px-2 py-0 path-focus-btn rounded-pill border shadow-sm"
                + (" active" if all_active else ""),
                title=(
                    "Add and highlight all discovered bridge paths on top of the current network (click again to remove)"
                    if bridge_addition
                    else "Highlight all discovered paths on canvas"
                ),
                **{
                    "aria-pressed": "true" if all_active else "false",
                    "data-path-json": json.dumps(highlight_paths),
                    **extra_attrs,
                },
            )
        )
    for item in highlight_paths:
        raw_path = [by_str.get(r, r) for r in item["raw"]]
        label, relations = chain_label(G, raw_path)
        pills.append(
            html.Button(
                [
                    html.I(className="bi bi-diagram-3 me-1 text-warning"),
                    label,
                ],
                className="btn btn-light btn-sm me-1 mb-1 px-2 py-0 path-focus-btn rounded-pill border shadow-sm",
                title=(
                    f"{relations}\nClick to add this bridge into the current network (click again to remove)."
                    if bridge_addition
                    else f"{relations}\nClick to add the path to the network and highlight it."
                ),
                **{
                    "aria-pressed": "false",
                    "data-path-json": json.dumps(item),
                    **extra_attrs,
                },
            )
        )
    return highlight_paths, html.Div(pills, className="d-flex flex-wrap mt-1") if pills else None


def _for_edge(children, edge: dict):
    """Bridge results tagged with the edge they were found for, so they are
    cleared when another edge is selected (they used to stay on screen)."""
    return html.Div(children, **{"data-bridge-edge": str((edge or {}).get("id", ""))})


def callbacks(app):
    @app.callback(
        Output("connect-node-select", "options"),
        Input("connect-node-select", "search_value"),
        State("connect-node-select", "value"),
        State("connect-node-select", "options"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_nodes(search_value, value, options, elements, session_data):
        if not search_value:
            return no_update
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return no_update

        shown_ids = {
            str(el["data"].get("raw_node_id", ""))
            for el in (elements or [])
            if "raw_node_id" in el.get("data", {})
        }
        found = search_nodes(G, search_value, shown_ids=shown_ids)
        selected = set(value or [])
        found_values = {o["value"] for o in found}
        # keep already-selected entities in the options so they stay displayed
        found += [o for o in (options or []) if o["value"] in selected - found_values]
        return found

    @app.callback(
        Output("search-full-graph-hint", "children"),
        Input("graph-node-search", "value"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def suggest_full_graph_nodes_for_search(query, elements, session_data):
        """When Search Nodes finds no match on the current Focus canvas, check the
        full G.pkl and offer one-click '+ Add <node> to canvas' buttons."""
        q = str(query or "").strip()
        if len(q) < 2 or q.startswith("@") or "->" in q or "→" in q or "," in q:
            return ""
        q_low = q.lower()
        shown_ids: set[str] = set()
        for el in (elements or []):
            d = el.get("data", {})
            if "source" in d:
                continue
            if "raw_node_id" in d:
                shown_ids.add(str(d["raw_node_id"]))
            aliases = d.get("aliases") or []
            hay = " ".join(
                str(x).lower()
                for x in [d.get("label", ""), d.get("name", ""), d.get("standardized_id", ""), *aliases]
                if x
            )
            if q_low in hay:
                return ""
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return ""
        matches = search_nodes(G, q, shown_ids=shown_ids)[:4]
        off_canvas = [m for m in matches if str(m["value"]) not in shown_ids]
        is_fuzzy = False
        if not off_canvas and len(q_low) >= 4:
            import difflib

            scored: list[tuple[float, str, str]] = []
            for nid, ndata in G.nodes(data=True):
                if str(nid) in shown_ids:
                    continue
                nm = str(ndata.get("name") or nid)
                cands = [nm, *(str(a) for a in (ndata.get("aliases") or ()) if a)]
                best = max(
                    (difflib.SequenceMatcher(None, q_low, c.lower()).ratio() for c in cands if c),
                    default=0.0,
                )
                if best >= 0.78:
                    scored.append((best, str(nid), nm))
            scored.sort(key=lambda t: (-t[0], -G.degree(t[1]), t[2].lower()))
            off_canvas = [{"value": nid, "label": nm} for _, nid, nm in scored[:3]]
            is_fuzzy = bool(off_canvas)
        if not off_canvas:
            return ""
        btns = []
        for m in off_canvas:
            nid = m["value"]
            nm = str(G.nodes[nid].get("name", nid)) if nid in G else m["label"].split(" · ")[0]
            deg = G.degree(nid) if nid in G else 0
            btns.append(
                html.Button(
                    [html.I(className="bi bi-plus-circle me-1"), f"Add {nm} ({deg} links)"],
                    className="btn btn-sm btn-warning text-dark rounded-pill py-0 px-2 me-1 mb-1 js-add-search-node-btn",
                    style={"fontSize": "0.75rem", "fontWeight": "600"},
                    title=f"Add {nm} from the full graph onto the current canvas (without reshuffling layout)",
                    **{"data-node-name": nm, "data-raw-id": str(nid)},
                )
            )
        header_msg = (
            f"ℹ️ No exact match for '{q}'. Did you mean (from full graph) — click to add:"
            if is_fuzzy
            else f"ℹ️ '{q}' is in the full graph (not yet on this Focus canvas) — click to add:"
        )
        return html.Div(
            [
                html.Div(
                    header_msg,
                    className="small text-warning mb-1",
                    style={"fontSize": "0.75rem"},
                ),
                html.Div(btns, className="d-flex flex-wrap"),
            ],
            className="p-2 rounded mt-1",
            style={"backgroundColor": "rgba(255, 193, 7, 0.14)", "border": "1px solid rgba(255, 193, 7, 0.45)"},
        )

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("connect-node-status", "children"),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("graph-node-search", "value", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Input("connect-node-btn", "n_clicks"),
        State("connect-node-select", "value"),
        State("connect-max-hops", "value"),
        State("search-bridge-mode-toggle", "value"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        State("expand-node-history", "data"),
        State("twohop-highlight-paths", "data"),
        prevent_initial_call=True,
    )
    def connect_node(_n, sources, max_hops, include_bridges, elements, session_data, layout_name,
                     repulsion, history, existing_highlights):
        sources = [sources] if isinstance(sources, str) else (sources or [])
        if not sources:
            return no_update, no_update, "Choose one or more entities first.", no_update, no_update, no_update
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError) as e:
            return no_update, no_update, f"Graph unavailable: {e}", no_update, no_update, no_update
        anchors = get_anchor_nodes(G)
        if not anchors:
            return no_update, no_update, (
                "No core nodes: core nodes are the entities named in the graph's question or "
                "search query, and none of them is in this graph (or no question was recorded, "
                "e.g. an uploaded file). Use Expand neighbors or Find Bridges instead."
            ), no_update, no_update, no_update
        name = lambda n: G.nodes[n].get("name", n)  # noqa: E731
        hops = int(max_hops or 3)
        use_bridges = bool(include_bridges) if include_bridges is not None else True

        all_paths, lines = {}, []
        valid_sources = [s for s in sources if s in G]
        for src in valid_sources:
            paths = best_paths_to_anchors(G, src, anchors, hops)
            if not paths:
                lines.append(f"⚠️ {name(src)}: no path to any core node within {hops} hops (try increasing Max hops)")
                continue
            bridge_names = set()
            for a, p in paths.items():
                all_paths[(src, a)] = p
                if use_bridges and len(p) == 2 and hops >= 2:
                    for b_idx, bp in enumerate(
                        find_bridge_paths(G, src, a, max_hops=hops, top_k=MAX_BRIDGE_PATHS_PER_PAIR)
                    ):
                        all_paths[(src, a, f"bridge_{b_idx}")] = bp
                        for mid in bp[1:-1]:
                            bridge_names.add(str(name(mid)))
            direct = sorted(name(a) for a, p in paths.items() if len(p) == 2)
            direct_str = f" (direct: {', '.join(direct)})" if direct else ""
            bridge_str = f" [bridges: {', '.join(sorted(bridge_names)[:5])}]" if bridge_names else ""
            lines.append(
                f"• {name(src)}: reaches {len(paths)}/{len(anchors - {src})} core nodes{direct_str}{bridge_str}"
            )

        # Pairwise bridge discovery when 2+ entities are selected
        if use_bridges and len(valid_sources) >= 2 and hops >= 2:
            pair_bridges = set()
            for i, s1 in enumerate(valid_sources):
                for s2 in valid_sources[i + 1 :]:
                    if G.has_edge(s1, s2):
                        all_paths[(s1, s2, "pair_direct")] = [s1, s2]
                    for b_idx, bp in enumerate(
                        find_bridge_paths(G, s1, s2, max_hops=hops, top_k=MAX_BRIDGE_PATHS_PER_PAIR)
                    ):
                        all_paths[(s1, s2, f"pair_bridge_{b_idx}")] = bp
                        for mid in bp[1:-1]:
                            pair_bridges.add(str(name(mid)))
            if pair_bridges:
                lines.append(f"• Pairwise intermediate bridges: {', '.join(sorted(pair_bridges)[:6])}")
        if not all_paths:
            return no_update, no_update, "\n".join(lines), no_update, no_update, no_update

        elements = elements or []
        shown_ids = {str(el["data"]["raw_node_id"]): el["data"]["id"]
                     for el in elements if "raw_node_id" in el.get("data", {})}
        raw_by_id = {v: k for k, v in shown_ids.items()}
        shown_pairs = {
            frozenset((str(raw_by_id.get(el["data"]["source"])), str(raw_by_id.get(el["data"]["target"]))))
            for el in elements if "source" in el.get("data", {})
        }
        new_elements, new_nodes = build_path_elements(G, all_paths, shown_ids, shown_pairs)
        new_nodes_count = len(new_nodes)
        new_edges_count = sum(1 for el in new_elements if "source" in el.get("data", {}))

        label = ", ".join(name(s) for s in sources[:3]) + ("…" if len(sources) > 3 else "")
        if new_elements:
            history = ((history or []) + [{
                "label": label,
                "nodes": [el["data"]["id"] for el in new_elements if "source" not in el["data"]],
                "edges": [el["data"]["id"] for el in new_elements if "source" in el["data"]],
            }])[-MAX_EXPAND_HISTORY:]

        all_elements = elements + new_elements
        for el in new_elements:
            d = el.get("data", {})
            if "raw_node_id" in d and "id" in d:
                shown_ids[str(d["raw_node_id"])] = d["id"]

        # Focus / select target nodes that are in the graph (both existing and newly added)
        already_in_view = [s for s in sources if s in shown_ids or str(s) in shown_ids]
        target_cy_ids = {
            shown_ids.get(s) or shown_ids.get(str(s))
            for s in already_in_view
        }
        new_cy_ids = {el["data"]["id"] for el in new_elements if "source" not in el["data"]}
        all_target_cy_ids = target_cy_ids | new_cy_ids
        if all_target_cy_ids:
            for el in all_elements:
                if el.get("data", {}).get("id") in all_target_cy_ids:
                    el["selected"] = True

        n_nodes = sum(1 for el in all_elements if "source" not in el.get("data", {}))
        if new_nodes_count == 0 or (layout_name in ("preset", "pathway_lr")):
            # Preserve the user's arranged node positions when no new nodes were added
            # or when client-side Pathway Flow / preset layout is active.
            layout = no_update
        else:
            layout = get_layout_config(layout_name or "fcose", repulsion, node_count=n_nodes)
            if layout.get("name") != "preset":
                # Re-run from current positions so the new paths settle in; the
                # timestamp makes Dash see a changed layout and run it again.
                layout = {**layout, "randomize": False, "animate": True, "_run": time.time()}

        if new_nodes_count == 0 and new_edges_count == 0:
            if already_in_view:
                already_names = ", ".join(f'"{name(s)}"' for s in already_in_view)
                status_text = f"ℹ️ {already_names} is ALREADY in the current network view (focused & highlighted in graph):\n" + "\n".join(lines)
            else:
                status_text = "ℹ️ All path nodes and connections already exist in the current network.\n" + "\n".join(lines)
        else:
            status_text = f"✓ Added {new_nodes_count} new node(s) and {new_edges_count} new edge(s) to network:\n" + "\n".join(lines)

        multi_hop_paths = [p for p in all_paths.values() if len(p) >= 3]
        paths_to_highlight = multi_hop_paths if multi_hop_paths else list(all_paths.values())
        existing = list(existing_highlights) if isinstance(existing_highlights, list) else []
        has_existing = len(existing) > 0
        highlight_paths, pills_div = _build_highlight_paths_and_pills(
            G, paths_to_highlight, all_elements, shown_ids, bridge_addition=has_existing
        )
        status_children = [html.Div(status_text)]
        if pills_div is not None:
            status_children.append(pills_div)

        if has_existing:
            # Additive merge: add newly connected nodes/paths into the existing
            # highlighted network in violet without wiping the user's current view.
            inherit_keep = all(isinstance(p, dict) and p.get("keep_context") for p in existing)
            seen_keys = {
                tuple(str(x) for x in (p.get("path") or []))
                for p in existing
                if isinstance(p, dict)
            }
            merged_highlights = list(existing)
            for item in highlight_paths:
                item["keep_context"] = inherit_keep
                key = tuple(str(x) for x in (item.get("path") or []))
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    merged_highlights.append(item)
            return all_elements, layout, status_children, history, no_update, merged_highlights

        search_query = ", ".join(name(s) for s in sources)
        return all_elements, layout, status_children, history, search_query, highlight_paths

    app.clientside_callback(
        """
        function(selected) {
            const nu = window.dash_clientside.no_update;
            const shown = document.querySelector("#edge-bridge-status [data-bridge-edge]");
            if (!shown || !Array.isArray(selected) || !selected.length) return nu;
            const id = String(selected[selected.length - 1].id || "");
            if (!id || id === shown.getAttribute("data-bridge-edge")) return nu;
            return "Another edge is selected; press Find Bridges (A–B–C) to search its bridges.";
        }
        """,
        Output("edge-bridge-status", "children", allow_duplicate=True),
        Input("cy", "selectedEdgeData"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("edge-bridge-status", "children"),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Input("find-edge-bridges-btn", "n_clicks"),
        State("cy", "tapEdgeData"),
        State("cy", "selectedEdgeData"),
        State("edge-bridge-top-k", "value"),
        State("edge-bridge-max-hops", "value"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        State("expand-node-history", "data"),
        prevent_initial_call=True,
    )
    def expand_edge_bridges(
        _n,
        tap_edge,
        selected_edges,
        top_k,
        max_hops,
        elements,
        session_data,
        layout_name,
        repulsion,
        history,
    ):
        edge = (selected_edges or [None])[-1] or tap_edge
        if not edge:
            return no_update, no_update, "Select a direct edge on the graph first.", no_update, no_update
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError) as e:
            return no_update, no_update, f"Graph unavailable: {e}", no_update, no_update

        elements = elements or []
        raw_by_cy_id = {}
        shown_ids = {}
        for el in elements:
            d = el.get("data", {})
            if "raw_node_id" in d and "id" in d:
                raw_id = d["raw_node_id"]
                raw_by_cy_id[d["id"]] = raw_id
                shown_ids[raw_id] = d["id"]
                shown_ids[str(raw_id)] = d["id"]

        u = raw_by_cy_id.get(edge.get("source"))
        v = raw_by_cy_id.get(edge.get("target"))
        if u is None or v is None or u not in G or v not in G:
            # Resolve by node name if needed
            by_name = {str(d.get("name", n)).lower(): n for n, d in G.nodes(data=True)}
            u = u if u in G else by_name.get(str(edge.get("source_name", "")).lower())
            v = v if v in G else by_name.get(str(edge.get("target_name", "")).lower())
        if u is None or v is None or u not in G or v not in G:
            return no_update, no_update, "Could not resolve endpoint nodes in the full graph.", no_update, no_update

        name = lambda n: G.nodes[n].get("name", n)  # noqa: E731
        hops = int(max_hops or 2)
        k = int(top_k or 5)
        bridge_paths = find_bridge_paths(G, u, v, max_hops=hops, top_k=k)
        if not bridge_paths:
            return (
                no_update,
                no_update,
                _for_edge(
                    f"⚠️ No intermediate bridge nodes found between {name(u)} and {name(v)} within {hops} hops.",
                    edge,
                ),
                no_update,
                no_update,
            )

        # Nothing is added, nothing is re-laid out, and existing highlighted paths are
        # preserved: clicking a pill below merges that bridge into the current network
        # in violet without overwriting or reshuffling the user's arranged diagram.
        highlight_paths, pills_div = _build_highlight_paths_and_pills(
            G, bridge_paths, elements, shown_ids, all_active=False, bridge_addition=True
        )
        missing = {n for bp in bridge_paths for n in bp if str(n) not in shown_ids}
        status_text = (
            f"✓ Found {len(bridge_paths)} bridge path(s) between {name(u)} and {name(v)}"
            + (f"; {len(missing)} node(s) are not on the canvas yet" if missing else "")
            + ". Click a bridge to overlay it onto the current network (violet):"
        )
        status_children = [html.Div(status_text)]
        if pills_div is not None:
            status_children.append(pills_div)
        return no_update, no_update, _for_edge(status_children, edge), no_update, no_update
