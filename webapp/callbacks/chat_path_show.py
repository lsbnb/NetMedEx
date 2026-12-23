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

from dash import ClientsideFunction, Input, Output, State, no_update

from netmedex.cytoscape_js import create_cytoscape_edge, create_cytoscape_node
from netmedex.utils import generate_stable_id
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.callbacks.node_connect import _snapshot_cy_positions
from webapp.callbacks.node_expand import MAX_EXPAND_HISTORY
from webapp.callbacks.path_search import find_multi_endpoint_paths
from webapp.components.chat import _snapshot_display_counts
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


# Common non-English names seen in replies -> graph node names. Replies are
# asked to keep node names, but older answers and some models translate them.
_SYNONYMS = {
    "白藜蘆醇": "resveratrol", "白藜芦醇": "resveratrol", "レスベラトロール": "resveratrol",
    "阿茲海默症": "alzheimer's disease", "阿茲海默": "alzheimer's disease",
    "阿爾茨海默病": "alzheimer's disease", "アルツハイマー病": "alzheimer's disease",
    "神經發炎": "neuroinflammation", "神經炎症": "neuroinflammation", "神経炎症": "neuroinflammation",
    "氧化壓力": "oxidative stress", "酸化ストレス": "oxidative stress",
    "細胞凋亡": "apoptosis", "アポトーシス": "apoptosis",
    "自噬": "autophagy", "オートファジー": "autophagy",
    "認知功能障礙": "cognitive impairment", "認知障礙": "cognitive impairment",
    "神經保護": "neuroprotection", "神経保護": "neuroprotection",
    "骨質疏鬆症": "osteoporosis", "骨粗鬆症": "osteoporosis",
    "成骨細胞": "osteoblast", "骨芽細胞": "osteoblast", "破骨細胞": "osteoclast",
    "淫羊藿苷": "icariin", "イカリイン": "icariin",
    "肝細胞癌": "hepatocellular carcinoma", "肝癌": "hepatocellular carcinoma",
    "神經退化性疾病": "neurodegenerative diseases", "神経変性疾患": "neurodegenerative diseases",
    "發炎": "inflammation", "炎症": "inflammation",
    "神經退化": "neurodegeneration", "神經退行性病變": "neurodegeneration",
    "神經退化病變": "neurodegeneration",
    "失智症": "dementia", "失智": "dementia", "癡呆": "dementia",
    "認知衰退": "cognitive decline", "自噬作用": "autophagy",
    "粒線體": "mitochondria", "粒線體功能障礙": "mitochondrial dysfunction",
    "溶酶體": "lysosome", "溶小體": "lysosome",
    "薑黃素": "curcumin", "姜黄素": "curcumin",
    "人參皂苷": "ginsenosides", "人参皂苷": "ginsenosides",
    "石杉鹼甲": "huperzine a",
    "類澱粉蛋白": "amyloid", "类淀粉蛋白": "amyloid", "澱粉樣蛋白": "amyloid",
    "nf-kb": "nf-kappab", "nfkb": "nf-kappab", "nf-kappa b": "nf-kappab",
    "abeta": "amyloid-beta", "amyloid-beta": "abeta",
    "gsk-3b": "gsk-3beta", "gsk3beta": "gsk-3beta",
    "ho-1": "hmox1", "hmox1": "ho-1",
    "nrf2": "nfe2l2", "nfe2l2": "nrf2",
}
# Longest first, so "阿茲海默症" wins over "阿茲海默" inside "阿茲海默症病理".
_SYNONYM_KEYS = sorted(_SYNONYMS, key=len, reverse=True)
_STEP_SPLIT = re.compile(r"\s*(?:[／/、;；,，&]|\band\b|\bor\b|和|及|與|と|や)\s*")
_LATIN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9αβγδκ'.+-]*(?:[ -][A-Za-z0-9αβγδκ][A-Za-z0-9αβγδκ'.+-]*)*"
)


def _candidates(name: str) -> list[str]:
    """Spellings to try for an entity name written in a reply."""
    base = _norm(name)
    out = [base]
    m = re.match(r"^(.*?)\s*[(（]([^()（）]+)[)）]\s*$", base)  # "Sirtuin-1 (SIRT1)", "Resveratrol (白藜蘆醇)"
    if m:
        out += [m.group(1).strip(), m.group(2).strip()]
    out += [c.replace("κ", "kappa").replace("β", "beta").replace("α", "alpha").replace("γ", "gamma").replace("δ", "delta") for c in list(out)]
    out += [_SYNONYMS[c] for c in list(out) if c in _SYNONYMS]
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


# Words that name a group, not one node: a name lookup picked an arbitrary member
# ("miRNA" -> mirna-21 through an alias). miRNA / lncRNA / SNP mentions are
# expanded with the category mapping that chat retrieval and graph building
# use (category_members); the rest have no category mapping and match nothing.
_GENERIC = {
    "mirna", "mirnas", "microrna", "micrornas", "gene", "genes", "protein", "proteins",
    "pathway", "pathways", "cytokine", "cytokines", "lncrna", "lncrnas", "snp", "snps",
}
MAX_CATEGORY_NODES = 6


def category_members(G, text: str) -> list:
    """Nodes of a category named generically ("microRNA", "アルツハイマー病関連miRNA",
    "SNPs"), most-cited first; [] when the text names no category. Uses the same
    triggers and matching as chat retrieval (find_query_anchor_nodes)."""
    from netmedex.graph import PubTatorGraphBuilder
    from netmedex.utils import (
        LNCRNA_QUERY_TRIGGERS,
        MIRNA_QUERY_TRIGGERS,
        SNP_QUERY_TRIGGERS,
        mentions_category_generically,
    )

    low = str(text).lower()
    if not any(
        mentions_category_generically(low, t)
        for t in (MIRNA_QUERY_TRIGGERS, SNP_QUERY_TRIGGERS, LNCRNA_QUERY_TRIGGERS)
    ):
        return []
    members = PubTatorGraphBuilder.find_query_anchor_nodes(G, low)
    return sorted(members, key=lambda n: (-len(G.nodes[n].get("pmids") or ()), str(n)))


def narrow_category(G, members: list, neighbours: list) -> list:
    """Members linked to the entities next to the category in the path
    (Resveratrol → microRNA → Neuroinflammation: miRNAs linked to either);
    otherwise the most-cited few."""
    linked = [m for m in members if any(G.has_edge(m, n) for n in neighbours)]
    linked.sort(key=lambda m: -sum(G.has_edge(m, n) for n in neighbours))
    return (linked or members)[: MAX_CATEGORY_NODES if linked else 3]


def resolve_steps(G, names: list[str], shown: set, index: dict | None = None) -> list[list]:
    """Graph nodes for each path step; category steps narrowed to the members
    that connect to the neighbouring steps."""
    index = index if index is not None else build_name_index(G)
    steps = [resolve_step(G, nm, shown, index) for nm in names]
    for i, nm in enumerate(names):
        members = category_members(G, nm)
        if not members:
            continue
        # A step like "アルツハイマー病関連miRNA" may also name an entity itself.
        own = [n for n in steps[i] if n not in members]
        around = [n for j in (i - 1, i + 1) if 0 <= j < len(steps) for n in steps[j]] + own
        steps[i] = own + narrow_category(G, members, around)
    return steps


def _lookup(G, text: str, shown: set, index: dict):
    if _norm(text) in _GENERIC:
        return None
    for cand in _candidates(text):
        nodes = index.get(cand)
        if nodes:
            return max(nodes, key=lambda n: (n in shown, G.degree(n)))
    return None


def _contains_lookup(G, text: str, shown: set, index: dict):
    """Last resort: a node name that contains the text as a whole word
    ("alzheimer" -> "alzheimer's disease"); best connected wins."""
    t = _norm(text)
    if len(t) < 4:
        return None
    # "-" also ends a word: the category "microrna" must not pick "microrna-134".
    pat = re.compile(r"(?<![a-z0-9-])" + re.escape(t) + r"(?![a-z0-9-])")
    hits = {n for k, nodes in index.items() if pat.search(k) for n in nodes}
    return max(hits, key=lambda n: (n in shown, G.degree(n))) if hits else None


def resolve_step(G, text: str, shown: set, index: dict | None = None) -> list:
    """Graph nodes named in one path step. A step can name several entities
    ("SIRT1上昇／miR-134低下", "STAT3/IL-1β") or mix languages
    ("レスベラトロール–セレンナノ粒子"); the whole text is tried first."""
    index = index if index is not None else build_name_index(G)
    hit = _lookup(G, text, shown, index)
    if hit is not None:
        return [hit]
    found = []
    for part in [p for p in _STEP_SPLIT.split(text) if p.strip()]:
        node = _lookup(G, part, shown, index)
        if node is not None:
            found.append(node)
            continue
        # Latin names inside other text: "SIRT1上昇" -> "SIRT1"
        for latin in _LATIN.findall(part):
            node = _lookup(G, latin, shown, index) or _contains_lookup(G, latin, shown, index)
            if node is not None:
                found.append(node)
        # Known non-English names inside a phrase: "阿茲海默症病理", "レスベラトロール–セレンナノ粒子"
        rest = part
        for key in _SYNONYM_KEYS:
            if key in rest:
                rest = rest.replace(key, " ")
                node = _lookup(G, _SYNONYMS[key], shown, index)
                if node is not None:
                    found.append(node)
    return list(dict.fromkeys(found))


def resolve_names(G, names: list[str], shown: set, index: dict | None = None) -> list:
    """First graph node for each name (None when not found)."""
    index = index if index is not None else build_name_index(G)
    return [(resolve_step(G, nm, shown, index) or [None])[0] for nm in names]


def _bridge(G, sources, targets, excluded=()):
    if not sources or not targets:
        return None
    paths = find_multi_endpoint_paths(
        G, sources, targets, max_hops=MAX_BRIDGE_HOPS, strict_direction=False,
        top_k=1, excluded_intermediates=excluded, exclude_generic=True,
    )
    return paths[0]["path"] if paths else None


def link_steps(G, steps: list[list]) -> list[list]:
    """Chains to highlight between consecutive resolved steps: every direct
    edge between the two steps, otherwise the highest ranked bridge (<= 3 edges)."""
    steps = [s for s in steps if s]
    if len(steps) == 1:
        return [[n] for n in steps[0]]
    step_nodes = {n for st in steps for n in st}
    chains = []
    for prev, nxt in zip(steps, steps[1:], strict=False):
        direct = [[a, b] for a in prev for b in nxt if a != b and G.has_edge(a, b)]
        if direct:
            chains += direct
            linked = {b for _, b in direct} | {a for a, _ in direct}
            for b in nxt:
                if b not in linked:
                    chains.append([b])
            continue
        bridged = _bridge(G, prev, nxt, step_nodes)
        chain = bridged or [prev[0], nxt[0]]
        chains.append(chain)
        chains.extend([b] for b in nxt if b != chain[-1])
    return chains


def path_nodes(G, resolved: list) -> list:
    """Single-entity steps as one ordered chain (bridges included)."""
    out: list = []
    for chain in link_steps(G, [[n] for n in resolved if n is not None]):
        for n in chain:
            if not out or out[-1] != n:
                out.append(n)
    return list(dict.fromkeys(out))


def _edge_score(G, u, v) -> tuple[int, float]:
    data = G.edges[u, v]
    support = len(data.get("relations") or {}) or len(data.get("pmids") or ()) or 0
    strength = float(data.get("evidence_score") or data.get("edge_weight") or 0.0)
    return (support, strength)


def _attach_standalone_nodes(
    G,
    chains: list[list],
    shown_ids: dict | set,
    active_raw_ids: set | None = None,
    max_direct: int = 3,
) -> list[list]:
    """Attach 1-node chains (e.g. Search/Chat '+ Add' or 'Add all') to the
    displayed subnetwork so added entities never float as disconnected islands."""
    shown_set = set(shown_ids)
    pool = shown_set | {n for c in chains for n in c}
    priority = set(active_raw_ids or ()) & pool
    out: list[list] = []
    seen_pairs: set[frozenset] = set()
    seen_chains: set[tuple] = set()

    def _emit(c: list):
        if len(c) == 2:
            pk = frozenset(c)
            if pk in seen_pairs:
                return
            seen_pairs.add(pk)
        tk = tuple(c)
        if tk not in seen_chains:
            seen_chains.add(tk)
            out.append(c)

    for chain in chains:
        if len(chain) >= 2:
            _emit(chain)
            continue
        if not chain:
            continue
        n = chain[0]
        if n not in G:
            _emit([n])
            continue

        direct = [nb for nb in G.neighbors(n) if nb != n and nb in pool]
        direct.sort(
            key=lambda nb: (
                nb in priority,
                nb in shown_set,
                *_edge_score(G, n, nb),
            ),
            reverse=True,
        )
        if direct:
            for nb in direct[:max_direct]:
                _emit([nb, n])
            continue

        # No direct neighbor on screen/in batch (e.g. dnmt3a/b before METTL3):
        # Prefer active pathway nodes, then search the rest of the canvas.
        bridged = _bridge(G, priority - {n}, [n]) or _bridge(G, pool - priority - {n}, [n])
        _emit(bridged or [n])

    return out


def _place(new_nodes, nodes, positions, center, G=None):
    """Positions for added nodes: next to an already-placed graph neighbor
    when available, otherwise next to the nearest path neighbour on screen."""
    placed = dict(positions)
    out = {}
    anchor_counts: dict = {}
    for k, n in enumerate(new_nodes):
        anchor_node = None
        if G is not None and n in G:
            nbrs = [nb for nb in G.neighbors(n) if nb in placed]
            if nbrs:
                anchor_node = max(
                    nbrs,
                    key=lambda nb: (nb in positions, G.degree(nb)),
                )
        if anchor_node is not None:
            ax, ay = placed[anchor_node]
            slot = anchor_counts.get(anchor_node, 0)
            anchor_counts[anchor_node] = slot + 1
            angle = 2 * math.pi * (slot + 1) / (max(len(new_nodes), slot + 2)) + 0.6
            out[n] = (ax + 160 * math.cos(angle), ay + 160 * math.sin(angle))
            placed[n] = out[n]
            continue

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


def build_path_elements(G, new_nodes, shown_ids: dict, positions: dict, path_pairs: set | None = None):
    """Cytoscape elements for the added nodes and their path edges.

    When ``path_pairs`` (set of frozensets of consecutive endpoints along the
    clicked path) is provided, only edges belonging to the clicked path are added
    so adding a high-degree hub (e.g. a disease node) never sprays dozens of
    unrelated background edges across the user's clean network.
    """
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
        if path_pairs is not None and frozenset((u, v)) not in path_pairs:
            continue
        data = dict(data)
        data["_id"] = generate_stable_id(f"edge_{u}_{v}")
        elements.append(create_cytoscape_edge((u, v, data), H, with_id=True))
    return elements


def build_snapshot_elements(G, state: dict) -> tuple[list[dict], dict]:
    """Reconstruct Cytoscape elements from a captured view snapshot state."""
    from netmedex.question_focus import find_question_anchors, radial_layout

    if not isinstance(state, dict):
        return [], {}
    raw_ids = state.get("visible_raw_ids") or []
    by_str = {str(n): n for n in G.nodes}
    target_nodes: list = []
    seen = set()
    for r in raw_ids:
        n = r if r in G else by_str.get(str(r))
        if n is not None and n not in seen:
            seen.add(n)
            target_nodes.append(n)
    if not target_nodes:
        return [], {}

    H = G.subgraph(target_nodes).copy()
    anchors = find_question_anchors(G)
    saved_pos = state.get("positions") if isinstance(state.get("positions"), dict) else {}
    fallback_pos = radial_layout(H, anchors & set(H.nodes)) if anchors & set(H.nodes) else {}

    id_map: dict = {}
    elements: list[dict] = []
    for idx, n in enumerate(target_nodes):
        data = H.nodes[n]
        stable_id = generate_stable_id(f"node_{n}")
        data["_id"] = stable_id
        id_map[n] = stable_id
        if isinstance(data.get("name"), str):
            data["name"] = data["name"].lower()
        data["is_anchor"] = n in anchors
        data["focus_core"] = True

        pos = saved_pos.get(str(n))
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            data["pos"] = (float(pos["x"]), float(pos["y"]))
        elif n in fallback_pos:
            data["pos"] = fallback_pos[n]
        else:
            angle = 2 * math.pi * idx / max(len(target_nodes), 1)
            data["pos"] = (220.0 * math.cos(angle), 220.0 * math.sin(angle))

        elements.append(create_cytoscape_node((n, data), size=30, degree=G.degree(n)))

    raw_pairs = state.get("visible_edge_pairs")
    allowed_pairs = None
    if isinstance(raw_pairs, list) and raw_pairs:
        allowed_pairs = {
            frozenset((str(pair[0]), str(pair[1])))
            for pair in raw_pairs
            if isinstance(pair, list | tuple) and len(pair) == 2
        }

    for u, v, edata in H.edges(data=True):
        if allowed_pairs is not None and frozenset((str(u), str(v))) not in allowed_pairs:
            continue
        ecopy = dict(edata)
        ecopy.setdefault(
            "type",
            "semantic" if ecopy.get("edge_type") == "semantic" else "co-occurrence",
        )
        ecopy.setdefault("relations", {})
        ecopy.setdefault("edge_width", ecopy.get("weight") or 1)
        ecopy["_id"] = generate_stable_id(f"edge_{u}_{v}")
        elements.append(create_cytoscape_edge((u, v, ecopy), H, with_id=True))

    return elements, id_map


def callbacks(app):
    app.clientside_callback(
        ClientsideFunction(namespace="chat_path", function_name="on_result"),
        Output("chat-path-ack", "data"),
        Input("chat-path-result", "data"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("cy", "layout", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("graph-node-search", "value", allow_duplicate=True),
        Output("chat-path-result", "data", allow_duplicate=True),
        Input("restore-view-snapshot-request", "data"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def restore_view_snapshot(request, session_data):
        if not isinstance(request, dict) or not isinstance(request.get("state"), dict):
            return no_update, no_update, no_update, no_update, no_update
        nonce = request.get("nonce")
        state = request["state"]
        try:
            G = load_graph_cached(resolve_session_savepath(session_data)["graph"])
        except (SessionPathError, OSError):
            return (
                no_update,
                no_update,
                no_update,
                no_update,
                {"nonce": nonce, "ok": False, "message": "Graph unavailable."},
            )

        elements, id_map = build_snapshot_elements(G, state)
        if not elements:
            return (
                no_update,
                no_update,
                no_update,
                no_update,
                {
                    "nonce": nonce,
                    "ok": False,
                    "message": "No snapshot nodes matched the current session graph.",
                },
            )

        from webapp.callbacks.graph_update import run_layout

        zoom = state.get("zoom")
        pan = state.get("pan")
        has_camera = (
            isinstance(zoom, int | float)
            and isinstance(pan, dict)
            and isinstance(pan.get("x"), int | float)
            and isinstance(pan.get("y"), int | float)
        )
        layout_cfg = run_layout(
            {"name": "preset", "fit": not has_camera, "padding": 60, "animate": False}
        )
        highlights = state.get("highlights") if isinstance(state.get("highlights"), list) else []
        n_nodes = sum(1 for el in elements if "source" not in (el.get("data") or {}))
        n_edges = len(elements) - n_nodes
        disp_nodes, disp_edges = _snapshot_display_counts(state)
        if disp_nodes <= 0:
            disp_nodes, disp_edges = n_nodes, n_edges
        result = {
            "nonce": nonce,
            "ok": True,
            "ids": list(id_map.values()),
            "message": f"Restored curated view ({disp_nodes} nodes, {disp_edges} edges)",
            "restore_camera": {"zoom": zoom, "pan": pan} if has_camera else None,
        }
        return elements, layout_cfg, highlights, "", result

    @app.callback(
        Output("cy", "elements", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("chat-path-result", "data", allow_duplicate=True),
        Input("chat-path-request", "data"),
        State("cy", "elements"),
        State("current-session-path", "data"),
        State("expand-node-history", "data"),
        State("twohop-highlight-paths", "data"),
        prevent_initial_call=True,
    )
    def show_chat_path(request, elements, session_data, history, existing_highlights):
        if not request or not (request.get("names") or request.get("raw_paths")):
            return no_update, no_update, no_update, no_update
        names = [str(n) for n in request.get("names") or []][:12]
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
        existing = list(existing_highlights) if isinstance(existing_highlights, list) else []
        id_to_raw = {str(cid): raw for raw, cid in shown_ids.items()}
        active_raw_ids = {
            id_to_raw[str(cid)]
            for item in existing
            if isinstance(item, dict)
            for cid in (item.get("path") or [])
            if str(cid) in id_to_raw
        }

        if request.get("raw_paths"):
            # Bridge paths from Find Bridges: exact graph paths, given by node id.
            by_str = {str(n): n for n in G.nodes}
            chains = [
                [by_str[str(r)] for r in p if str(r) in by_str]
                for p in request["raw_paths"][:10]
            ]
            chains = [c for c in chains if c]
            steps = [[n] for c in chains for n in c]
            missing = []
        else:
            steps = resolve_steps(G, names, set(shown_ids))
            missing = [nm for nm, st in zip(names, steps, strict=True) if not st]
            if request.get("entity_sync"):
                chains = [[n] for step in steps for n in step]
            else:
                chains = link_steps(G, steps)

        chains = _attach_standalone_nodes(
            G, chains, shown_ids, active_raw_ids=active_raw_ids
        )
        nodes = list(dict.fromkeys(n for chain in chains for n in chain))
        if not nodes:
            return no_update, no_update, no_update, {
                "nonce": nonce, "ok": False,
                "message": "Mentioned in abstract only (not annotated as graph nodes by PubTator3): " + ", ".join(names),
            }

        new_nodes = [n for n in nodes if n not in shown_ids]
        new_elements = []
        if new_nodes:
            req_pos = request.get("positions") or {}
            by_str_nodes = {str(n): n for n in G.nodes}
            positions = {
                by_str_nodes[k]: (p["x"], p["y"])
                for k, p in req_pos.items()
                if k in by_str_nodes and isinstance(p, dict) and "x" in p
            }
            center = request.get("center") or {}
            path_pairs = {
                frozenset((u, v))
                for chain in chains
                for u, v in zip(chain, chain[1:], strict=False)
            }
            new_elements = build_path_elements(
                G, new_nodes, shown_ids,
                _place(new_nodes, nodes, positions, (center.get("x", 0.0), center.get("y", 0.0)), G=G),
                path_pairs=path_pairs if path_pairs else None,
            )

        id_of = dict(shown_ids)
        for el in new_elements:
            d = el["data"]
            if "source" not in d and "raw_node_id" in d:
                id_of[d["raw_node_id"]] = d["id"]
        path = [id_of.get(n) for n in nodes if id_of.get(n)]
        name = lambda n: G.nodes[n].get("name", str(n))  # noqa: E731
        # Additive merge only when explicitly requested (Find Bridges / "+ Entity" sync);
        # clicking a Chat path line cleanly spotlights that path like clicking a single node.
        merge_mode = bool(request.get("merge"))
        if merge_mode and existing:
            keep_context = all(
                isinstance(p, dict) and p.get("keep_context") for p in existing
            )
        elif request.get("merge"):
            keep_context = True
        else:
            keep_context = False
        new_highlight = [
            {
                "path": [id_of[n] for n in chain if n in id_of],
                "names": [name(n) for n in chain],
                "source": "edge_bridge" if merge_mode else "chat_text",
                "keep_context": keep_context,
                **({"is_bridge_addition": True} if merge_mode else {}),
                **({"raw": [str(n) for n in chain]} if request.get("raw_paths") else {}),
            }
            for chain in chains
        ]
        if merge_mode and existing:
            seen_keys = {
                tuple(str(x) for x in (p.get("path") or []))
                for p in existing
                if isinstance(p, dict)
            }
            highlight = list(existing)
            for item in new_highlight:
                key = tuple(str(x) for x in (item.get("path") or []))
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    highlight.append(item)
        elif request.get("no_spotlight") and not existing:
            # Adding node(s) onto an un-dimmed canvas (e.g. Search Nodes "+ Add"
            # or Chat "+ Entity (+KG)"): keep the entire original graph visible
            # at 100% opacity instead of activating a dimming spotlight.
            highlight = no_update
        else:
            highlight = new_highlight

        named = sum(len(st) for st in steps)
        def describe_chain(chain):
            label = name(chain[0])
            for a, b in zip(chain, chain[1:], strict=False):
                label += (" → " if G.has_edge(a, b) else " · no bridge · ") + name(b)
            return label

        parts = [" ; ".join(describe_chain(chain) for chain in chains[:4])]
        if new_nodes:
            parts.append(f"added {len(new_nodes)} node(s) to the view")
        if len(nodes) > named:
            parts.append("linked through intermediate nodes")
        if missing:
            parts.append(
                "mentioned in abstract only — not annotated as a graph node by PubTator3: "
                + ", ".join(missing)
            )
        result = {"nonce": nonce, "ok": True, "ids": path, "message": "; ".join(parts),
                  "keep_context": keep_context}

        if not new_elements:
            return no_update, highlight, no_update, result
        added_nodes = [el["data"]["id"] for el in new_elements if "source" not in el["data"]]
        added_edges = [el["data"]["id"] for el in new_elements if "source" in el["data"]]
        hist_label = (
            "bridge" if (merge_mode and request.get("raw_paths"))
            else ("entity sync" if request.get("entity_sync") else "chat path")
        )
        history = ((history or []) + [{
            "label": hist_label,
            "nodes": added_nodes,
            "edges": added_edges,
            "pre_positions": _snapshot_cy_positions(elements),
        }])[-MAX_EXPAND_HISTORY:]
        return elements + new_elements, highlight, history, result
