from __future__ import annotations

import json
import logging
import math
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Literal

import networkx as nx

from netmedex.cytoscape_html_template import HTML_TEMPLATE
from netmedex.edge_direction import edge_source_node
from netmedex.relation_types import (
    get_relation_display_name,
    is_directional_relation,
    normalize_relation_type,
)

logger = logging.getLogger(__name__)

SHAPE_JS_MAP = {"PARALLELOGRAM": "RHOMBOID"}
COMMUNITY_NODE_PATTERN = re.compile(r"^c\d+$")


def save_as_html(G: nx.Graph, savepath: str, layout="preset"):
    # Load vendor JS files for embedding
    vendor_dir = Path(__file__).parent / "vendor"
    js_contents = {}
    js_files = {
        "cytoscape_js_lib": "cytoscape.min.js",
        "layout_base_js": "layout-base.js",
        "cose_base_js": "cose-base.js",
        "fcose_js": "cytoscape-fcose.js",
    }

    for key, filename in js_files.items():
        filepath = vendor_dir / filename
        if filepath.exists():
            with open(filepath, encoding="utf-8") as f:
                js_contents[key] = f.read()
        else:
            logger.warning(
                f"Vendor JS file not found: {filepath}. HTML export may rely on CDNs if template defaults are kept."
            )
            js_contents[key] = ""  # Fallback logic handled in template or keep as empty

    with open(savepath, "w", encoding="utf-8") as f:
        cytoscape_js = create_cytoscape_js(G, style="cyjs")
        f.write(
            HTML_TEMPLATE.format(
                cytoscape_js=json.dumps(cytoscape_js),
                layout=layout,
                provenance_comment=_provenance_comment(G),
                **js_contents,
            )
        )


def _provenance_comment(G: nx.Graph) -> str:
    """Build settings as an HTML comment at the top of the exported file."""
    from netmedex.provenance import get_provenance, provenance_text

    text = provenance_text(get_provenance(G.graph, G))
    return "<!--\n" + text.replace("--", "- -") + "\n-->\n"


def save_as_json(G: nx.Graph, savepath: str):
    with open(savepath, "w") as f:
        cytoscape_js = create_cytoscape_js(G, style="dash")
        f.write(json.dumps(cytoscape_js))


def create_cytoscape_js(G: nx.Graph, style: Literal["dash", "cyjs"] = "cyjs"):
    """
    Creates Cytoscape JSON with paranoid ID validation and REAL-TIME PRINTING for debugging.
    """
    start_t = time.time()
    print(f"\n>>> [CYJS-DEBUG] Starting export at {start_t}")

    # Track exactly which node IDs (UUIDs) we are sending to the browser
    final_node_uuids = set()
    valid_nodes_for_export = []

    skipped_missing_id = 0
    skipped_duplicates = 0

    # 1. Collect and Validate Nodes
    for node_id, node_attr in G.nodes(data=True):
        uuid = node_attr.get("_id")
        if not uuid:
            print(f">>> [CYJS-DEBUG] Skipping node {node_id}: No '_id' attribute.")
            skipped_missing_id += 1
            continue

        if "pmids" not in node_attr:
            print(f">>> [CYJS-DEBUG] Skipping node {node_id}: No 'pmids' attribute.")
            skipped_missing_id += 1
            continue

        if uuid in final_node_uuids:
            skipped_duplicates += 1
            continue

        final_node_uuids.add(uuid)
        valid_nodes_for_export.append((node_id, node_attr))

    # 2. Collect and Filter Edges
    valid_edges_for_export = []
    skipped_missing_source = 0
    skipped_missing_target = 0

    for u, v, edge_attr in G.edges(data=True):
        source_uuid = G.nodes[u].get("_id")
        target_uuid = G.nodes[v].get("_id")

        if not source_uuid or source_uuid not in final_node_uuids:
            skipped_missing_source += 1
            # print(f">>> [CYJS-DEBUG] Edge filtered: source {source_uuid} not in nodes.")
            continue

        if not target_uuid or target_uuid not in final_node_uuids:
            skipped_missing_target += 1
            # print(f">>> [CYJS-DEBUG] Edge filtered: target {target_uuid} not in nodes.")
            continue

        valid_edges_for_export.append((u, v, edge_attr))

    # Calculate edge type counts for debugging
    edge_types = defaultdict(int)
    for _, _, d in valid_edges_for_export:
        edge_types[d.get("type", "unknown")] += 1

    print(
        f">>> [CYJS-DEBUG] Summary: Nodes({len(valid_nodes_for_export)}), Edges({len(valid_edges_for_export)}). "
        f"Types: {dict(edge_types)}. "
        f"Filtered: MissingID={skipped_missing_id}, Dups={skipped_duplicates}, "
        f"NoSource={skipped_missing_source}, NoTarget={skipped_missing_target}"
    )

    # Calculate node degrees for sizing
    node_degrees = {node_id: G.degree(node_id) for node_id, _ in valid_nodes_for_export}
    if node_degrees:
        min_deg = min(node_degrees.values())
        max_deg = max(node_degrees.values())
    else:
        min_deg = max_deg = 0

    MIN_SIZE, MAX_SIZE = 25, 65

    def get_node_size(nid):
        deg = node_degrees.get(nid, 0)
        if max_deg == min_deg:
            return MIN_SIZE
        norm = (deg - min_deg) / (max_deg - min_deg)
        return MIN_SIZE + (norm * (MAX_SIZE - MIN_SIZE))

    # Convert to Cytoscape format
    nodes_json = [
        create_cytoscape_node(
            (nid, attr), size=get_node_size(nid), degree=node_degrees.get(nid, 0)
        )
        for nid, attr in valid_nodes_for_export
    ]
    edges_json = [
        create_cytoscape_edge((u, v, attr), G, with_id=True)
        for u, v, attr in valid_edges_for_export
    ]

    print(f">>> [CYJS-DEBUG] Export finished in {time.time() - start_t:.4f}s")

    if style == "cyjs":
        return nodes_json + edges_json
    return {"elements": {"nodes": nodes_json, "edges": edges_json}}


def _xy(pos) -> tuple[float, float] | None:
    """Node position as plain floats. networkx layouts return numpy arrays, which
    an ``isinstance(pos, (list, tuple))`` check silently rejected -- every node then
    fell back to a hash-based ring and the browser layout started from scratch."""
    if pos is None:
        return None
    try:
        x, y = float(pos[0]), float(pos[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return (x, y)


def create_cytoscape_node(node, size=25, degree=0):
    def convert_shape(shape):
        return SHAPE_JS_MAP.get(shape, shape).lower()

    node_id, node_attr = node
    is_community_node = bool(COMMUNITY_NODE_PATTERN.search(str(node_id)))
    node_type = "Community" if is_community_node else node_attr.get("type", "Gene")
    from netmedex.graph_data import NODE_COLOR_MAP, NODE_SHAPE_MAP

    node_color = node_attr.get("color") or NODE_COLOR_MAP.get(node_type, "#888888")
    label_color = node_attr.get("label_color", "#000000")
    node_shape = convert_shape(node_attr.get("shape") or NODE_SHAPE_MAP.get(node_type, "ELLIPSE"))
    pmids = list(node_attr.get("pmids") or [])
    num_articles = node_attr.get("num_articles")
    if num_articles is None:
        num_articles = len(pmids)
    mesh = node_attr.get("mesh") or str(node_id)
    label = node_attr.get("name") or str(node_id)

    node_info = {
        "data": {
            "id": node_attr.get("_id") or str(node_id),
            "raw_node_id": str(node_id),
            **({"expansion": node_attr["expansion"], "expansion_changed": int(node_attr.get("changed", False))}
               if node_attr.get("expansion") else {}),
            "parent": node_attr.get("parent", None),
            "color": node_color,
            "label_color": label_color,
            "label": label,
            "aliases": list(node_attr.get("aliases", [])),
            "shape": node_shape,
            "pmids": pmids,
            "num_articles": num_articles,
            "standardized_id": mesh,
            "node_type": node_type,
            "is_community": is_community_node,
            "node_size": size,
            "is_anchor": bool(node_attr.get("is_anchor")),
            "focus_core": bool(node_attr.get("focus_core")),
            "degree": degree,
        },
    }

    # Compound (parent/community) nodes in Cytoscape.js MUST NOT have an explicit position property;
    # Cytoscape.js dynamically bounds parent nodes based on the layout of their member nodes.
    if not is_community_node:
        pos = _xy(node_attr.get("pos"))
        if pos is not None:
            node_info["position"] = {
                "x": round(pos[0], 3),
                "y": round(pos[1], 3),
            }
        else:
            import hashlib
            import math

            h = int(hashlib.md5(str(node_id).encode()).hexdigest(), 16)
            angle = (h % 360) * (math.pi / 180.0)
            radius = 250 + (h % 250)
            node_info["position"] = {
                "x": round(radius * math.cos(angle), 3),
                "y": round(radius * math.sin(angle), 3),
            }
    else:
        node_info["classes"] = "top-center"

    return node_info


def _convert_sets_to_lists(obj):
    if isinstance(obj, set):
        return list(obj)
    elif isinstance(obj, dict):
        return {k: _convert_sets_to_lists(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_convert_sets_to_lists(item) for item in obj]
    return obj


def _extract_primary_relation(edge_attr: dict) -> tuple[str, float]:
    if "confidences" in edge_attr and edge_attr["confidences"]:
        relation_confidences = {}
        for pmid_confidences in edge_attr["confidences"].values():
            for relation, confidence in pmid_confidences.items():
                if relation not in relation_confidences:
                    relation_confidences[relation] = []
                relation_confidences[relation].append(confidence)
        avg_confidences = {
            rel: sum(confs) / len(confs) for rel, confs in relation_confidences.items()
        }
        if avg_confidences:
            primary_relation = max(avg_confidences, key=avg_confidences.get)
            return normalize_relation_type(primary_relation), avg_confidences[primary_relation]

    if "relations" in edge_attr and edge_attr["relations"]:
        all_relations = set()
        for relations in edge_attr["relations"].values():
            if isinstance(relations, (set, list)):
                all_relations.update(relations)
            elif isinstance(relations, str):
                all_relations.add(relations)

        if len(all_relations) > 1 and "co-mention" in all_relations:
            all_relations.remove("co-mention")

        if all_relations:
            for rel in all_relations:
                if rel != "co-mention":
                    return normalize_relation_type(rel), 0.5
            return normalize_relation_type(list(all_relations)[0]), 0.5

    return "interacts_with", 0.0


def create_cytoscape_edge(edge, G, with_id=True):
    node_id_1, node_id_2, edge_attr = edge
    if edge_attr["type"] == "community":
        pmids = list(edge_attr["pmids"])
    else:
        pmids = list(edge_attr["relations"].keys())

    primary_relation, confidence = _extract_primary_relation(edge_attr)
    is_directional = is_directional_relation(primary_relation)
    relation_display = get_relation_display_name(primary_relation)

    source_id = G.nodes[node_id_1]["_id"]
    target_id = G.nodes[node_id_2]["_id"]
    source_name = G.nodes[node_id_1]["name"]
    target_name = G.nodes[node_id_2]["name"]
    source_raw_id = str(node_id_1)
    target_raw_id = str(node_id_2)

    direction_known = True
    source_node = edge_source_node(G, node_id_1, node_id_2, edge_attr)
    if source_node is None and edge_attr.get("source_id") is not None:
        direction_known = False
    if source_node == node_id_2:
        source_id, target_id = target_id, source_id
        source_name, target_name = target_name, source_name
        source_raw_id, target_raw_id = target_raw_id, source_raw_id

    relations = _convert_sets_to_lists(edge_attr.get("relations", {}))

    # Robust edge type resolution:
    # - keep explicit types as-is
    # - infer semantic when confidence metadata exists
    # - default to "node" for unknown/legacy values
    raw_edge_type = edge_attr.get("type")
    if raw_edge_type in {"node", "semantic", "community"}:
        resolved_edge_type = raw_edge_type
    else:
        resolved_edge_type = "semantic" if edge_attr.get("confidences") else "node"

    # Aggregate publication years, citation impact, and Original vs Review consensus
    pmid_metadata = (G.graph.get("pmid_metadata") or {}) if hasattr(G, "graph") else {}
    edge_years: list[int] = []
    total_citations = 0
    impact_scores: list[float] = []
    original_pmid_count = 0
    review_pmid_count = 0
    if pmid_metadata and pmids:
        import datetime
        import re as _re

        from netmedex.utils import calculate_citation_weight

        cur_year = datetime.datetime.now().year
        for p in pmids:
            meta = pmid_metadata.get(p) or pmid_metadata.get(str(p))
            if not isinstance(meta, dict):
                continue
            m_yr = _re.search(r"(\d{4})", str(meta.get("date") or ""))
            if m_yr:
                edge_years.append(int(m_yr.group(1)))
            c_cnt = meta.get("citation_count")
            if isinstance(c_cnt, (int, float)) and c_cnt > 0:
                total_citations += int(c_cnt)
            if c_cnt is not None or meta.get("date"):
                impact_scores.append(calculate_citation_weight(c_cnt, meta.get("date"), cur_year))
            if meta.get("is_review") is True or str(meta.get("study_category") or "").lower() == "review":
                review_pmid_count += 1
            elif meta.get("study_category"):
                original_pmid_count += 1

    consensus_tier = None
    if original_pmid_count >= 2:
        consensus_tier = "High Consensus"
    elif original_pmid_count == 1:
        consensus_tier = "Original Study"
    elif review_pmid_count > 0:
        consensus_tier = "Review-Only"

    edge_data = {
        "source": source_id,
        **({"expansion": edge_attr["expansion"], "added_pmids": edge_attr.get("added_pmids", [])}
           if edge_attr.get("expansion") else {}),
        "target": target_id,
        "label": relation_display,
        "weight": round(max(float(edge_attr["edge_width"] or 0), 1), 1),
        "pmids": pmids,
        "edge_type": resolved_edge_type,
        "relations": relations,
        "primary_relation": primary_relation,
        "relation_display": relation_display,
        "relation_confidence": round(confidence, 2) if confidence > 0 else None,
        # Set by netmedex.edge_evidence.annotate_evidence_ranks (rebuild_graph);
        # drives the Graph tab's evidence-strength filter.
        "evidence_score": edge_attr.get("evidence_score"),
        "evidence_rank": edge_attr.get("evidence_rank"),
        "evidence_support": edge_attr.get("evidence_support"),
        "max_year": max(edge_years) if edge_years else None,
        "min_year": min(edge_years) if edge_years else None,
        "total_citations": total_citations,
        "citation_impact": round(sum(impact_scores) / len(impact_scores), 3) if impact_scores else None,
        "original_pmid_count": original_pmid_count,
        "review_pmid_count": review_pmid_count,
        "consensus_tier": consensus_tier,
        "source_name": source_name,
        "target_name": target_name,
        "source_raw_id": source_raw_id,
        "target_raw_id": target_raw_id,
        "confidences": edge_attr.get("confidences", None),
        "evidences": edge_attr.get("evidences", None),
        "mechanism_events": edge_attr.get("mechanism_events", None),
    }

    if is_directional and direction_known:
        edge_data["is_directional"] = True

    edge_info = {"data": edge_data}
    if with_id:
        # NOTE: Using a timestamp-based suffix here could force a redraw, but let's stick to stable IDs first
        # and just ensure they are valid.
        edge_info["data"]["id"] = edge_attr["_id"]

    return edge_info
