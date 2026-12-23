"""Expand a selected node with its strongest neighbors from the full graph.

The interactive view is pruned to a few thousand edges, so on a large
knowledge graph most of a node's relations are not on screen. Expanding pulls
the next batch of the selected node's neighbors from the full session graph,
ranked by how many papers support the connecting edge, and appends them
(plus their edges to anything already shown) around the node. Repeated
clicks page through further neighbors; Undo removes the last batch.
"""
from __future__ import annotations

import math

from dash import Input, Output, State, callback_context, no_update

from netmedex.cytoscape_js import create_cytoscape_edge, create_cytoscape_node
from netmedex.utils import generate_stable_id
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.callbacks.node_connect import _apply_restored_positions, _snapshot_cy_positions
from webapp.utils import SessionPathError, resolve_session_savepath

MAX_EXPAND_HISTORY = 20


def _edge_support(data: dict) -> int:
    return len(data.get("relations") or {})


def _max_confidence(data: dict) -> float:
    best = 0.0
    for by_rel in (data.get("confidences") or {}).values():
        for conf in by_rel.values():
            if conf is not None and conf > best:
                best = conf
    return best


def rank_neighbors(G, node, exclude: set, node_types: list[str] | None, min_support: int):
    """Neighbors of ``node`` not yet shown, strongest connection first."""
    candidates = []
    for nb in G.neighbors(node):
        if nb in exclude:
            continue
        if node_types and G.nodes[nb].get("type") not in node_types:
            continue
        data = G.edges[node, nb]
        support = _edge_support(data)
        if support < min_support:
            continue
        candidates.append((support, _max_confidence(data), G.degree(nb), nb))
    candidates.sort(reverse=True)
    return [nb for *_, nb in candidates]


def build_expansion_elements(G, center, new_nodes, shown_ids: dict, center_pos):
    """Cytoscape elements for ``new_nodes`` and every edge linking them to the
    center, to each other, or to an already-shown node. ``shown_ids`` maps raw
    node id -> element id currently on screen (kept so edges attach to them)."""
    H = G.subgraph(set(new_nodes) | set(shown_ids)).copy()
    for n, data in H.nodes(data=True):
        data["_id"] = shown_ids.get(n) or shown_ids.get(str(n)) or generate_stable_id(f"node_{n}")
        if isinstance(data.get("name"), str):
            data["name"] = data["name"].lower()

    cx, cy = center_pos
    radius = 180 + 6 * len(new_nodes)
    elements = []
    for i, n in enumerate(new_nodes):
        angle = 2 * math.pi * i / max(len(new_nodes), 1)
        H.nodes[n]["pos"] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
        elements.append(
            create_cytoscape_node((n, H.nodes[n]), size=30, degree=G.degree(n))
        )

    new_set = set(new_nodes)
    for u, v, data in H.edges(data=True):
        if u not in new_set and v not in new_set:
            continue  # already on screen (or deliberately pruned there)
        data = dict(data)
        data["_id"] = data.get("_id") or generate_stable_id(f"edge_{u}_{v}")
        elements.append(create_cytoscape_edge((u, v, data), H, with_id=True))
    return elements


def callbacks(app):
    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("expand-node-status", "children"),
        Output("expand-node-history", "data"),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Input("expand-node-btn", "n_clicks"),
        Input("expand-node-undo-btn", "n_clicks"),
        # Same undo from the Connect or Edge Bridge panel: Node Info (and its Undo)
        # hides as soon as the view changes and the selection is lost.
        Input("connect-undo-btn", "n_clicks"),
        Input("edge-bridge-undo-btn", "n_clicks"),
        # One Undo on the canvas for every way of adding (Expand, Connect, bridges, chat paths)
        Input("canvas-undo-btn", "n_clicks"),
        State("cy", "tapNode"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("expand-node-count", "value"),
        State("expand-node-types", "value"),
        State("expand-node-multi-pmid", "value"),
        State("expand-node-history", "data"),
        State("twohop-highlight-paths", "data"),
        prevent_initial_call=True,
    )
    def expand_node(_expand, _undo, _connect_undo, _edge_undo, _canvas_undo, tap_node, elements, session_data, count, node_types,
                    multi_pmid, history, existing_highlights):
        elements = elements or []
        history = history or []
        existing = list(existing_highlights) if isinstance(existing_highlights, list) else []
        trigger = callback_context.triggered[0]["prop_id"].split(".")[0]

        if trigger in ("expand-node-undo-btn", "connect-undo-btn", "edge-bridge-undo-btn", "canvas-undo-btn"):
            unpinned_indices = [
                i for i, h in enumerate(history)
                if not (isinstance(h, dict) and h.get("pinned") is True)
            ]
            if not unpinned_indices:
                msg = "Nothing unpinned to undo." if history else "Nothing to undo."
                return no_update, no_update, msg, no_update, no_update
            idx = unpinned_indices[-1]
            last = history[idx]
            next_history = history[:idx] + history[idx + 1:]
            still_referenced = {
                str(cid)
                for h in next_history
                if isinstance(h, dict)
                for cid in (h.get("nodes") or []) + (h.get("edges") or [])
            }
            drop_nodes = set(last.get("nodes") or []) - still_referenced
            drop_edges = set(last.get("edges") or []) - still_referenced
            kept = [
                el for el in elements
                if el.get("data", {}).get("id") not in (drop_nodes | drop_edges)
            ]
            pre_pos = last.get("pre_positions") if isinstance(last, dict) else None
            if pre_pos:
                kept = _apply_restored_positions(kept, pre_pos)
            next_highlights = no_update
            if existing:
                next_highlights = [
                    p for p in existing
                    if not (isinstance(p, dict) and any(str(x) in drop_nodes for x in (p.get("path") or [])))
                ]
            restored_layout = (
                {"name": "preset", "fit": False, "animate": True, "animationDuration": 280}
                if pre_pos
                else no_update
            )
            return kept, restored_layout, f"Removed {len(drop_nodes)} node(s) added from {last.get('label', 'last addition')}.", next_history, next_highlights

        if not tap_node or not tap_node.get("data"):
            return no_update, no_update, "Select a node first.", no_update, no_update
        center = tap_node["data"].get("raw_node_id")
        label = tap_node["data"].get("label", center)
        try:
            graph_path = resolve_session_savepath(session_data)["graph"]
            G = load_graph_cached(graph_path)
        except (SessionPathError, OSError) as e:
            return no_update, no_update, f"Graph unavailable: {e}", no_update, no_update
        if center not in G:
            return no_update, no_update, f"{label} is not in the full graph.", no_update, no_update

        shown_ids = {
            el["data"]["raw_node_id"]: el["data"]["id"]
            for el in elements
            if "raw_node_id" in el.get("data", {})
        }
        min_support = 2 if multi_pmid else 1
        ranked = rank_neighbors(G, center, set(shown_ids), node_types or None, min_support)
        new_nodes = ranked[: int(count or 10)]
        if not new_nodes:
            hidden = sum(1 for nb in G.neighbors(center) if nb not in shown_ids)
            hint = " Try unticking the ≥2-paper filter or clearing the type filter." if hidden else ""
            return no_update, no_update, f"No more neighbors to add for {label}.{hint}", no_update, no_update

        pos = tap_node.get("position") or {}
        new_elements = build_expansion_elements(
            G, center, new_nodes, shown_ids, (pos.get("x", 0.0), pos.get("y", 0.0))
        )
        added_nodes = [el["data"]["id"] for el in new_elements if "source" not in el["data"]]
        added_edges = [el["data"]["id"] for el in new_elements if "source" in el["data"]]
        history = (history + [{
            "label": label,
            "nodes": added_nodes,
            "edges": added_edges,
            "pre_positions": _snapshot_cy_positions(elements),
        }])[
            -MAX_EXPAND_HISTORY:
        ]
        # If a pathway spotlight is active, add the newly expanded edges into
        # twohop-highlight-paths (violet overlay) so they appear immediately
        # inside the curated subnetwork instead of being dimmed to 6%.
        next_highlights = no_update
        if existing and added_nodes:
            center_cy_id = str(tap_node["data"].get("id") or shown_ids.get(center) or "")
            inherit_keep = all(isinstance(p, dict) and p.get("keep_context") for p in existing)
            merged = list(existing)
            for el in new_elements:
                d = el.get("data", {})
                if "source" in d and "target" in d:
                    merged.append({
                        "path": [str(d["source"]), str(d["target"])],
                        "names": [str(d.get("source_name") or d["source"]), str(d.get("target_name") or d["target"])],
                        "edge_ids": [str(d["id"])] if d.get("id") else [],
                        "is_bridge_addition": True,
                        "source": "edge_bridge",
                        "keep_context": inherit_keep,
                    })
            next_highlights = merged
        remaining = len(ranked) - len(new_nodes)
        status = (
            f"Added {len(new_nodes)} neighbors of {label} "
            f"({len(added_edges)} edges); {remaining} more available."
        )
        append_layout = {"name": "preset", "fit": False, "animate": False}
        return elements + new_elements, append_layout, status, history, next_highlights
