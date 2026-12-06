"""Question-focused view of a literature network.

A network built from hundreds of articles is too dense to read whole (443 nodes
/ 1,050 edges on the test graph). The Graph tab therefore opens on the part of
it that answers the user's question:

* **anchors** -- entities named in the question (the user's original question,
  the LLM-converted query, or the LLM-inferred query for an uploaded file),
* **bridges** -- the strongest A-B-C intermediates between pairs of anchors,
* the **top-k neighbours** of each anchor by evidence strength,

laid out radially with the anchors in the centre. The rest of the network stays
available as the base map: Expand / Connect / Search pull nodes from it, and the
user's additions are kept when filters change.

On the test graphs this view has 18-29 nodes instead of ~400.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

import networkx as nx

TOP_NEIGHBOURS = 5
BRIDGES_PER_PAIR = 2
MAX_CATEGORY_ANCHORS = 10  # a generic "microRNA" may match dozens of miRNA nodes
MAX_FOCUS_PATHWAYS = 4
MAX_FOCUS_MECHANISM_HUBS = 6
MIN_NAME_LENGTH = 3


def question_texts(graph_attrs: dict) -> list[str]:
    """Question and query texts recorded for the graph (build provenance first)."""
    prov = graph_attrs.get("build_provenance") or {}
    texts = [
        prov.get("user_query"),
        prov.get("pubtator_query"),
        prov.get("inferred_query"),
        *(prov.get("source_queries") or []),
    ]
    texts.append(graph_attrs.get("query"))
    seen, out = set(), []
    for t in texts:
        if t and str(t).strip() and str(t) not in seen:
            seen.add(str(t))
            out.append(str(t))
    return out


def _node_names(data: dict, node) -> list[str]:
    names = [data.get("name") or str(node)]
    aliases = data.get("aliases")
    if isinstance(aliases, str):
        names.append(aliases)
    elif isinstance(aliases, list | set | tuple):
        names.extend(a for a in aliases if a)
    return [str(n).lower().strip() for n in names if n and len(str(n).strip()) >= MIN_NAME_LENGTH]


def _is_community(node) -> bool:
    return str(node).startswith("c") and str(node)[1:].isdigit()


def _article_count(data: dict) -> int:
    count = data.get("num_articles")
    if count is None:
        count = len(data.get("pmids") or [])
    return int(count or 0)


def _singular(name: str) -> str:
    """Crude English singular of the last word, for matching "osteoblasts" in a
    question to an "osteoblast" node and back. Names ending in -ss/-us/-is
    (osteoporosis, virus) are left alone."""
    if len(name) > 4 and name.endswith("ies"):
        return name[:-3] + "y"
    if len(name) > 4 and name.endswith("s") and not name.endswith(("ss", "us", "is")):
        return name[:-1]
    return name


def _whole_word(stem: str) -> re.Pattern:
    """Whole-word match of a name in singular or plural form."""
    if stem.endswith("y") and len(stem) > 3:
        forms = rf"(?:{re.escape(stem)}|{re.escape(stem[:-1])}ies)"
    else:
        forms = rf"{re.escape(stem)}(?:s|es)?"
    return re.compile(rf"(?<![\w-]){forms}(?![\w-])")


def find_question_anchors(graph: nx.Graph, texts: list[str] | None = None) -> set:
    """Nodes named in the question.

    Names and aliases must match as whole words: the substring match used for
    the render safety caps also matched "rat" inside "resveratrol" and
    "inflammation" inside "neuroinflammation". A generic category mention
    ("microRNA", "SNP", "lncRNA") adds the category's most-cited nodes, capped
    at MAX_CATEGORY_ANCHORS.
    """
    from netmedex.graph import PubTatorGraphBuilder

    texts = question_texts(graph.graph) if texts is None else texts
    text = " ".join(texts).lower()
    if not text.strip():
        return set()

    literal, substring = set(), set()
    for node, data in graph.nodes(data=True):
        if _is_community(node):
            continue
        names = _node_names(data, node)
        stems = {_singular(n) for n in names}
        # Cheap prefilter; "therapy" must also pass for "therapies".
        if any(n in text for n in [*names, *(t[:-1] if t.endswith("y") else t for t in stems)]):
            substring.add(node)
            if any(_whole_word(n).search(text) for n in stems):
                literal.add(node)

    # Category expansion from the existing matcher, minus its substring hits.
    category = PubTatorGraphBuilder.find_query_anchor_nodes(graph, text) - substring
    # Ties broken by id: set order differs between processes (hash seed), and two
    # workers must open the same view.
    top_category = sorted(category, key=lambda n: (-_article_count(graph.nodes[n]), str(n)))
    return literal | set(top_category[:MAX_CATEGORY_ANCHORS])


def _strength(data: dict) -> float:
    score = data.get("evidence_score")
    if isinstance(score, int | float):
        return float(score)
    weight = data.get("edge_weight")
    return float(weight) if isinstance(weight, int | float) else 0.0


def focus_node_set(graph: nx.Graph, anchors: set, top_k: int = TOP_NEIGHBOURS) -> set:
    """Anchors, the best A-B-C bridges between anchor pairs, and each anchor's
    top-k neighbours by evidence strength."""
    anchors = {a for a in anchors if a in graph}
    nodes = set(anchors)
    anchor_list = sorted(anchors, key=str)
    for i, a in enumerate(anchor_list):
        for b in anchor_list[i + 1 :]:
            common = set(graph[a]) & set(graph[b])
            common -= anchors
            ranked = sorted(
                common,
                key=lambda m: (-min(_strength(graph[a][m]), _strength(graph[b][m])), str(m)),
            )
            nodes.update(ranked[:BRIDGES_PER_PAIR])
    for a in anchor_list:
        ranked = sorted(graph[a], key=lambda m: (-_strength(graph[a][m]), str(m)))
        nodes.update(m for m in ranked[:top_k] if not _is_community(m))
    if top_k >= 2 and anchor_list:
        one_hop = set()
        for a in anchor_list:
            one_hop.update(m for m in graph[a] if m not in nodes and not _is_community(m))
        pathway_hits = sorted(
            (n for n in one_hop if graph.nodes[n].get("type") == "Pathway"),
            key=lambda n: (
                -int(bool(graph.nodes[n].get("is_shared_core"))),
                -_article_count(graph.nodes[n]),
                -graph.degree(n),
                str(n),
            ),
        )
        nodes.update(pathway_hits[:MAX_FOCUS_PATHWAYS])
        one_hop -= set(pathway_hits[:MAX_FOCUS_PATHWAYS])
        hub_hits = sorted(
            (
                n
                for n in one_hop
                if graph.nodes[n].get("type") in {"Gene", "Chemical"}
                and _article_count(graph.nodes[n]) >= 2
            ),
            key=lambda n: (
                -int(bool(graph.nodes[n].get("is_shared_core"))),
                -_article_count(graph.nodes[n]),
                -graph.degree(n),
                str(n),
            ),
        )
        nodes.update(hub_hits[:MAX_FOCUS_MECHANISM_HUBS])
    return nodes


def radial_layout(graph: nx.Graph, anchors: set, spacing: float = 150.0) -> dict:
    """Anchors on the inner ring, other nodes on rings by hop distance from the
    nearest anchor. Each node's angle follows the mean angle of its neighbours
    on the ring inside it, which keeps edges short and mostly radial.

    ``spacing`` is the minimum arc length between neighbours on a ring; nodes
    are up to 65 px wide plus a label, so 150 keeps them apart."""
    anchors = [a for a in sorted(anchors, key=str) if a in graph]
    if not anchors:
        return {}
    dist = nx.multi_source_dijkstra_path_length(graph, anchors, weight=lambda u, v, d: 1)
    max_level = max(dist.values(), default=0)
    unreachable = [n for n in graph if n not in dist]
    levels: dict[int, list] = defaultdict(list)
    for node, d in dist.items():
        levels[d].append(node)
    if unreachable:
        levels[max_level + 1] = sorted(unreachable, key=str)

    # Anchor order: greedy chain through anchor-anchor links (fewer crossings).
    order = [max(anchors, key=lambda a: (graph.degree(a), str(a)))]
    remaining = set(anchors) - set(order)
    while remaining:
        last = order[-1]
        nxt = max(remaining, key=lambda a: (graph.has_edge(last, a), graph.degree(a), str(a)))
        order.append(nxt)
        remaining.discard(nxt)

    pos, angle = {}, {}
    radius = 0.0
    for level in sorted(levels):
        ring = order if level == 0 else levels[level]
        n = len(ring)
        if level == 0 and n == 1:
            radius = 0.0
        else:
            radius = max(radius + spacing * (1.6 if level else 1.2), n * spacing / (2 * math.pi))
        if level == 0:
            targets = {node: 2 * math.pi * i / n for i, node in enumerate(ring)}
        else:
            targets = {}
            for node in ring:
                inner = [angle[m] for m in graph[node] if m in angle]
                if inner:
                    targets[node] = math.atan2(
                        sum(math.sin(t) for t in inner), sum(math.cos(t) for t in inner)
                    ) % (2 * math.pi)
                else:
                    targets[node] = 0.0
        ordered = sorted(ring, key=lambda m: (targets[m], str(m)))
        # Even spacing in target order, rotated so nodes sit near their targets.
        offset = 0.0
        if level and ordered:
            base = [2 * math.pi * i / n for i in range(n)]
            offset = math.atan2(
                sum(math.sin(targets[m] - b) for m, b in zip(ordered, base, strict=True)),
                sum(math.cos(targets[m] - b) for m, b in zip(ordered, base, strict=True)),
            )
        for i, node in enumerate(ordered):
            theta = (2 * math.pi * i / n + offset) if n > 1 or level else 0.0
            if level == 0 and n == 1:
                theta = 0.0
            angle[node] = theta
            pos[node] = (radius * math.cos(theta), radius * math.sin(theta))
    return pos


def apply_question_focus(
    graph: nx.Graph, base_anchors: set, keep_nodes: set | None = None, top_k: int = TOP_NEIGHBOURS
) -> nx.Graph | None:
    """The question subnetwork of an already-filtered ``graph``, with radial
    positions and ``is_anchor`` marks. ``keep_nodes`` (the user's additions)
    are kept if they survived the filters. Returns None when no anchor is in
    the graph, so the caller can fall back to the full view."""
    anchors = {a for a in base_anchors if a in graph}
    if not anchors:
        return None
    core = focus_node_set(graph, anchors, top_k)
    nodes = set(core)
    if keep_nodes:
        nodes |= {n for n in graph if str(n) in keep_nodes}
    # Canonical node/edge order: adjacency order of a rebuilt graph can differ
    # between processes, which changed BFS tie-breaks and so the layout.
    view = graph.subgraph(nodes)
    sub = graph.__class__()
    sub.graph.update(graph.graph)
    sub.add_nodes_from((n, dict(view.nodes[n])) for n in sorted(view.nodes, key=str))
    sub.add_edges_from(
        (u, v, dict(d))
        for u, v, d in sorted(
            ((min(a, b, key=str), max(a, b, key=str), d) for a, b, d in view.edges(data=True)),
            key=lambda e: (str(e[0]), str(e[1])),
        )
    )
    for node, data in sub.nodes(data=True):
        data["is_anchor"] = node in anchors
        # Core = derived from the question; other nodes were added by the user
        # and are the only ones carried over when a filter change rebuilds.
        data["focus_core"] = node in core
        data["parent"] = data.get("parent") if data.get("parent") in sub else None
    sub.graph["view"] = "focus"
    sub.graph["focus_anchor_count"] = len(anchors)
    nx.set_node_attributes(sub, radial_layout(sub, anchors), "pos")
    return sub
