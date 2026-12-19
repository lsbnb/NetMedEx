"""Direction of a directed edge in the (undirected) knowledge graph."""
from __future__ import annotations


def edge_source_node(G, node_1, node_2, edge_data: dict | None = None, source_id: str | None = None):
    """Which endpoint a directed edge starts from, or None when unknown.

    `source_id` normally is one of the endpoints. In graphs saved before the
    normalization fix it can name a node that was merged into an endpoint
    afterwards ("se nanoparticle_chemical" folded into another Chemical); the
    edge used to be drawn reversed then. The absorbed node is recognised by its
    type suffix ("..._chemical", "MESH:..._Disease") or its name among the
    endpoint's aliases."""
    if edge_data is None:
        edge_data = G.edges[node_1, node_2]
    resolved_source_id = source_id if source_id is not None else edge_data.get("source_id")
    if resolved_source_id is None:
        return None
    if resolved_source_id in (node_1, node_2):
        return resolved_source_id
    sid = str(resolved_source_id)
    suffix = sid.rsplit("_", 1)[-1].lower() if "_" in sid else ""
    by_type = [n for n in (node_1, node_2) if str(G.nodes[n].get("type", "")).lower() == suffix]
    if len(by_type) == 1:
        return by_type[0]
    name = sid.rsplit("_", 1)[0].lower()
    by_alias = [
        n for n in (node_1, node_2)
        if name in {str(a).lower() for a in (G.nodes[n].get("aliases") or ())}
        or name == str(G.nodes[n].get("name", "")).lower()
    ]
    return by_alias[0] if len(by_alias) == 1 else None
