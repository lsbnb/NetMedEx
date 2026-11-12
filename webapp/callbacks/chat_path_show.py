"""Show a path mentioned in a chat reply on the network.

Every line of an assistant reply that names a path ("A —[inhibits]→ B",
"A → B → C") is clickable (clientside_scripts_v10.js). The click sends the
entity names here; they are matched to nodes of the full session graph, any
that are not in the current view (the question focus shows a few dozen of
several hundred nodes) are added next to the path, and the path is
highlighted. Added nodes go into the Expand history, so Undo removes them.
"""
from __future__ import annotations

import math
import re

import networkx as nx
from dash import ClientsideFunction, Input, Output, State, no_update

from netmedex.cytoscape_js import create_cytoscape_edge, create_cytoscape_node
from netmedex.utils import generate_stable_id
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.callbacks.node_expand import MAX_EXPAND_HISTORY
from webapp.utils import SessionPathError, resolve_session_savepath

MAX_BRIDGE_HOPS = 3  # A and B not linked directly: show a path of up to 3 edges


def _norm(text: str) -> str:
    text = re.sub(r"[*`_]+", " ", str(text))
    text = text.replace("‐", "-").replace("–", "-")
    return re.sub(r"\s+", " ", text).strip(" .;,:：-").lower()


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and len(word) > 4 and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _candidates(name: str) -> list[str]:
    """Spellings to try for an entity name written in a reply."""
    base = _norm(name)
    out = [base]
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", base)  # "Sirtuin-1 (SIRT1)"
    if m:
        out += [m.group(1).strip(), m.group(2).strip()]
    out += [_singular(c) for c in list(out)]
    out += [c.replace("-", " ") for c in list(out)] + [c.replace(" ", "-") for c in list(out)]
    seen, result = set(), []
    for c in out:
        if len(c) >= 2 and c not in seen:
            seen.add(c)
            result.append(c)
    return result


def build_name_index(G) -> dict[str, list]:
    index: dict[str, list] = {}
    for n, d in G.nodes(data=True):
        keys = {str(n).lower()}
        for key in ("name", "label"):
            if d.get(key):
                keys.add(_norm(d[key]))
        for alias in d.get("aliases") or []:
            if alias:
                keys.add(_norm(alias))
        for k in list(keys):
            keys.add(_singular(k))
        for k in keys:
            index.setdefault(k, []).append(n)
    return index


def resolve_names(G, names: list[str], shown: set, index: dict | None = None) -> list:
    """Graph node for each name (None when not found). Among nodes sharing a
    name, one already on screen wins, then the best-connected one."""
    index = index if index is not None else build_name_index(G)
    resolved = []
    for name in names:
        hit = None
        for cand in _candidates(name):
            nodes = index.get(cand)
            if nodes:
                hit = max(nodes, key=lambda n: (n in shown, G.degree(n)))
                break
        resolved.append(hit)
    return resolved


def path_nodes(G, resolved: list) -> list:
    """The resolved nodes in order; two consecutive nodes without a direct
    edge are joined by the shortest path of up to MAX_BRIDGE_HOPS edges."""
    chain = [n for n in resolved if n is not None]
    out: list = []
    for i, n in enumerate(chain):
        if i and n != out[-1] and not G.has_edge(out[-1], n):
            try:
                bridge = nx.shortest_path(G, out[-1], n)
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                bridge = None
            if bridge and len(bridge) - 1 <= MAX_BRIDGE_HOPS:
                out.extend(bridge[1:-1])
        if not out or out[-1] != n:
            out.append(n)
    return out


def _place(new_nodes, nodes, positions, center):
    """Positions for added nodes: next to the nearest path neighbour on screen."""
    placed = dict(positions)
    out = {}
    for k, n in enumerate(new_nodes):
        i = nodes.index(n)
        anchor = None
        for step in range(1, len(nodes)):
            for j in (i - step, i + step):
                if 0 <= j < len(nodes) and nodes[j] in placed:
                    anchor = placed[nodes[j]]
                    break
            if anchor:
                break
        ax, ay = anchor or center
        angle = 2 * math.pi * (k + 1) / (len(new_nodes) + 1) + 0.6
        out[n] = (ax + 160 * math.cos(angle), ay + 160 * math.sin(angle))
        placed[n] = out[n]
    return out


def build_path_elements(G, new_nodes, shown_ids: dict, positions: dict):
    """Cytoscape elements for the added nodes and their edges to anything shown."""
    H = G.subgraph(set(new_nodes) | set(shown_ids)).copy()
    for n, data in H.nodes(data=True):
        data["_id"] = shown_ids.get(n) or generate_stable_id(f"node_{n}")
        if isinstance(data.get("name"), str):
            data["name"] = data["name"].lower()
    elements = []
    for n in new_nodes:
        H.nodes[n]["pos"] = positions[n]
        elements.append(create_cytoscape_node((n, H.nodes[n]), size=30, degree=G.degree(n)))
    new_set = set(new_nodes)
    for u, v, data in H.edges(data=True):
        if u not in new_set and v not in new_set:
            continue
        data = dict(data)
        data["_id"] = generate_stable_id(f"edge_{u}_{v}")
        elements.append(create_cytoscape_edge((u, v, data), H, with_id=True))
    return elements


def callbacks(app):
    app.clientside_callback(
        ClientsideFunction(namespace="chat_path", function_name="on_result"),
        Output("chat-path-ack", "data"),
        Input("chat-path-result", "data"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("chat-path-result", "data"),
        Input("chat-path-request", "data"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("expand-node-history", "data"),
        prevent_initial_call=True,
    )
    def show_chat_path(request, elements, session_data, history):
        if not request or not request.get("names"):
            return no_update, no_update, no_update, no_update
        names = [str(n) for n in request["names"]][:12]
        nonce = request.get("nonce")
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return no_update, no_update, no_update, {"nonce": nonce, "ok": False,
                                                     "message": "Graph unavailable."}
        elements = elements or []
        shown_ids = {
            el["data"]["raw_node_id"]: el["data"]["id"]
            for el in elements
            if "raw_node_id" in el.get("data", {})
        }
        resolved = resolve_names(G, names, set(shown_ids))
        missing = [nm for nm, n in zip(names, resolved, strict=True) if n is None]
        nodes = path_nodes(G, resolved)
        if not nodes:
            return no_update, no_update, no_update, {
                "nonce": nonce, "ok": False,
                "message": "Not in this network: " + ", ".join(names),
            }

        new_nodes = [n for n in nodes if n not in shown_ids]
        new_elements = []
        if new_nodes:
            positions = {
                n: (p["x"], p["y"])
                for n, p in ((n, (request.get("positions") or {}).get(str(n))) for n in nodes)
                if isinstance(p, dict) and "x" in p
            }
            center = request.get("center") or {}
            new_elements = build_path_elements(
                G, new_nodes, shown_ids,
                _place(new_nodes, nodes, positions, (center.get("x", 0.0), center.get("y", 0.0))),
            )

        id_of = dict(shown_ids)
        for el in new_elements:
            d = el["data"]
            if "source" not in d and "raw_node_id" in d:
                id_of[d["raw_node_id"]] = d["id"]
        path = [id_of.get(n) for n in nodes if id_of.get(n)]
        highlight = [{
            "path": path,
            "names": [G.nodes[n].get("name", str(n)) for n in nodes],
            "source": "chat_text",
        }]

        parts = [" → ".join(G.nodes[n].get("name", str(n)) for n in nodes)]
        if new_nodes:
            parts.append(f"added {len(new_nodes)} node(s) to the view")
        if len(nodes) > len([n for n in resolved if n is not None]):
            parts.append("linked through intermediate nodes")
        if missing:
            parts.append("not in this network: " + ", ".join(missing))
        result = {"nonce": nonce, "ok": True, "ids": path, "message": "; ".join(parts)}

        if not new_elements:
            return no_update, highlight, no_update, result
        added_nodes = [el["data"]["id"] for el in new_elements if "source" not in el["data"]]
        added_edges = [el["data"]["id"] for el in new_elements if "source" in el["data"]]
        history = ((history or []) + [{
            "label": "chat path", "nodes": added_nodes, "edges": added_edges,
        }])[-MAX_EXPAND_HISTORY:]
        return elements + new_elements, highlight, history, result
