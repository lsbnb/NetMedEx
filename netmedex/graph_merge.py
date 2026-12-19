"""Merge multiple saved NetMedEx knowledge graphs by deduplicated PMIDs."""

from __future__ import annotations

import logging
import math
from typing import Any

import networkx as nx

from netmedex.edge_evidence import annotate_evidence_ranks
from netmedex.node_merge import _canonical_key, merge_duplicate_nodes
from netmedex.question_focus import find_question_anchors, radial_layout
from netmedex.utils import generate_stable_id

logger = logging.getLogger(__name__)


def _is_community_node(node: Any, data: dict[str, Any] | None = None) -> bool:
    if isinstance(data, dict) and data.get("is_community"):
        return True
    s = str(node)
    return s.startswith("c") and s[1:].isdigit()


def _normalize_pmids(raw: Any) -> set[str]:
    if not raw:
        return set()
    return {str(p) for p in raw if p is not None and str(p).strip()}


def _clean_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    if isinstance(raw, list | tuple | set):
        return list(raw)
    return [raw]


def _dedup_list(items: Any) -> list[Any]:
    out: list[Any] = []
    seen_hashable: set[Any] = set()
    for item in items or ():
        try:
            if item in seen_hashable:
                continue
            seen_hashable.add(item)
            out.append(item)
        except TypeError:
            if item not in out:
                out.append(item)
    return out


def _merge_per_pmid_dict(dst: dict, src: dict) -> dict:
    out = dict(dst or {})
    for pmid, val in (src or {}).items():
        key = str(pmid)
        if key not in out:
            if isinstance(val, list | tuple):
                out[key] = _dedup_list(val)
            elif isinstance(val, set):
                out[key] = set(val)
            elif isinstance(val, dict):
                out[key] = dict(val)
            else:
                out[key] = val
            continue
        cur = out[key]
        if isinstance(cur, list) and isinstance(val, list | tuple | set):
            out[key] = _dedup_list([*cur, *val])
        elif isinstance(cur, set) and isinstance(val, set | list | tuple):
            out[key] = cur | set(val)
        elif isinstance(cur, dict) and isinstance(val, dict):
            merged_d = dict(cur)
            merged_d.update(val)
            out[key] = merged_d
    return out


def _infer_lang_fallback(text: str) -> str:
    try:
        from webapp.chat_language import infer_display_language

        return infer_display_language(text)
    except Exception:
        return "English"


def preview_join_stats(graphs: list[nx.Graph]) -> dict[str, Any]:
    """Compute preview statistics (deduplicated PMIDs, union nodes, shared core)."""
    all_pmids: set[str] = set()
    concept_sessions: dict[str, set[int]] = {}
    concept_pmids: dict[str, set[str]] = {}
    concept_display: dict[str, str] = {}

    for idx, G in enumerate(graphs):
        if G is None:
            continue
        all_pmids.update(str(p) for p in (G.graph.get("pmid_title") or {}).keys())
        all_pmids.update(str(p) for p in (G.graph.get("pmid_abstract") or {}).keys())
        for n, d in G.nodes(data=True):
            if _is_community_node(n, d):
                continue
            all_pmids.update(_normalize_pmids(d.get("pmids")))
            name = str(d.get("name") or n).strip()
            ckey = _canonical_key(name) or str(n).lower()
            ctype = str(d.get("type") or "")
            key = f"{ckey}::{ctype}"
            concept_sessions.setdefault(key, set()).add(idx)
            concept_pmids.setdefault(key, set()).update(_normalize_pmids(d.get("pmids")))
            if key not in concept_display or len(name) < len(concept_display[key]):
                concept_display[key] = name

    shared_keys = [k for k, sids in concept_sessions.items() if len(sids) >= 2]
    shared_keys.sort(key=lambda k: (-len(concept_pmids.get(k, ())), concept_display.get(k, k)))
    return {
        "articles": len(all_pmids),
        "union_nodes": len(concept_sessions),
        "shared_nodes": len(shared_keys),
        "top_shared_names": [concept_display[k] for k in shared_keys[:6]],
    }


def synthesize_joined_query(
    queries: list[str],
    *,
    llm_client=None,
    preferred_language: str | None = None,
) -> tuple[str, bool]:
    """Synthesize a concise integrated research question from multiple queries.

    Returns ``(joined_query, used_llm)``.
    """
    unique: list[str] = []
    seen: set[str] = set()
    for q in queries or []:
        text = " ".join(str(q or "").split()).strip()
        if text and text not in seen:
            seen.add(text)
            unique.append(text)

    if not unique:
        return "Joined Biomedical Network", False
    if len(unique) == 1:
        return unique[0], False

    target_lang = preferred_language or _infer_lang_fallback(unique[0])

    if llm_client is not None:
        has_client = bool(
            getattr(llm_client, "client", None)
            or getattr(llm_client, "anthropic_client", None)
            or (callable(getattr(llm_client, "is_available", None)) and llm_client.is_available())
        )
        completion_fn = getattr(llm_client, "chat_completion_text", None)
        if has_client and callable(completion_fn):
            bullet_queries = "\n".join(f"- {q}" for q in unique)
            sys_prompt = (
                "You synthesize multiple literature search queries into ONE concise, coherent "
                "biomedical research question that preserves all key interventions, targets, "
                "and disease concepts. Output ONLY the single integrated question text without "
                "quotes, markdown, numbering, or explanation."
            )
            user_prompt = (
                f"Target language: {target_lang}\n"
                f"Source queries:\n{bullet_queries}\n\n"
                "Return one concise integrated research question:"
            )
            try:
                raw = completion_fn(
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    temperature=0.2,
                    max_tokens=160,
                    timeout=35.0,
                )
                cleaned = " ".join(str(raw or "").split()).strip(" \"'「」『』`*")
                if cleaned:
                    return cleaned, True
            except Exception as exc:
                logger.warning("LLM query synthesis failed, falling back to join: %s", exc)

    combined = " + ".join(unique)
    if len(combined) > 160:
        combined = combined[:157].rstrip() + "..."
    return combined, False


def _union_aliases(dst: dict, src_aliases: Any) -> list[str]:
    seen = {str(a) for a in (dst.get("aliases") or []) if a}
    for a in src_aliases or ():
        if a:
            seen.add(str(a))
    return sorted(seen)


def _node_session_tag(idx: int, label: str | None) -> str:
    clean = str(label or "").strip()
    return f"S{idx + 1}: {clean[:48]}" if clean else f"Session {idx + 1}"


def merge_graphs(
    graphs: list[nx.Graph],
    *,
    joined_query: str,
    source_labels: list[str] | None = None,
    language: str | None = None,
    mode: str = "union",
) -> tuple[nx.Graph, dict[str, Any]]:
    """Merge 2+ NetMedEx graphs by deduplicating PMIDs and unifying nodes."""
    if len(graphs) < 2:
        raise ValueError("At least two graphs are required to join networks")

    labels = list(source_labels or [])
    G_merged = nx.Graph()

    pmid_title: dict[str, Any] = {}
    pmid_abstract: dict[str, Any] = {}
    pmid_metadata: dict[str, Any] = {}
    source_queries: list[str] = []
    pubtator_queries: list[str] = []
    inferred_queries: list[str] = []
    joined_from: list[dict[str, Any]] = []
    has_semantic = False
    weighting_method = None
    ner_schema_version = None

    for idx, src in enumerate(graphs):
        gattrs = src.graph or {}
        if gattrs.get("edge_method") == "semantic":
            has_semantic = True
        if not weighting_method and gattrs.get("weighting_method"):
            weighting_method = gattrs["weighting_method"]
        if not ner_schema_version and gattrs.get("ner_schema_version"):
            ner_schema_version = gattrs["ner_schema_version"]

        for k, v in (gattrs.get("pmid_title") or {}).items():
            pmid_title.setdefault(str(k), v)
        for k, v in (gattrs.get("pmid_abstract") or {}).items():
            pmid_abstract.setdefault(str(k), v)
        for k, v in (gattrs.get("pmid_metadata") or {}).items():
            sk = str(k)
            if sk not in pmid_metadata:
                pmid_metadata[sk] = dict(v) if isinstance(v, dict) else v
            elif isinstance(pmid_metadata[sk], dict) and isinstance(v, dict):
                merged_meta = dict(pmid_metadata[sk])
                for mk, mv in v.items():
                    if merged_meta.get(mk) in (None, "", []):
                        merged_meta[mk] = mv
                pmid_metadata[sk] = merged_meta

        src_q = str(gattrs.get("question") or gattrs.get("query") or "").strip()
        lbl = labels[idx] if idx < len(labels) and labels[idx] else src_q
        prov = gattrs.get("build_provenance") or {}
        candidate_qs = [src_q, *(prov.get("source_queries") or [])]
        for q in candidate_qs:
            q_clean = str(q or "").strip()
            if q_clean and q_clean not in source_queries:
                source_queries.append(q_clean)
        pq = str(prov.get("pubtator_query") or "").strip()
        if pq and pq not in pubtator_queries:
            pubtator_queries.append(pq)
        iq = str(prov.get("inferred_query") or "").strip()
        if iq and iq not in inferred_queries:
            inferred_queries.append(iq)

        joined_from.append(
            {
                "label": lbl or f"Network {idx + 1}",
                "query": src_q,
                "articles": len(gattrs.get("pmid_title") or {}),
                "nodes": sum(1 for n, d in src.nodes(data=True) if not _is_community_node(n, d)),
            }
        )

        stag = _node_session_tag(idx, lbl)

        for n, d in src.nodes(data=True):
            if _is_community_node(n, d):
                continue
            pmids = _normalize_pmids(d.get("pmids"))
            if n not in G_merged:
                species = dict(d.get("study_species_by_pmid") or {})
                G_merged.add_node(
                    n,
                    name=str(d.get("name") or n),
                    type=d.get("type") or "Entity",
                    mesh=d.get("mesh", "-"),
                    color=d.get("color", "#64748b"),
                    label_color=d.get("label_color", "#1e293b"),
                    shape=d.get("shape", "ellipse"),
                    marked=bool(d.get("marked", False)),
                    pmids=set(pmids),
                    aliases=sorted({str(a) for a in (d.get("aliases") or []) if a}),
                    study_species_by_pmid=species,
                    source_sessions=[stag],
                    parent=None,
                )
            else:
                kd = G_merged.nodes[n]
                kd["pmids"] = _normalize_pmids(kd.get("pmids")) | pmids
                kd["aliases"] = _union_aliases(kd, d.get("aliases"))
                kd["study_species_by_pmid"] = _merge_per_pmid_dict(
                    kd.get("study_species_by_pmid") or {},
                    d.get("study_species_by_pmid") or {},
                )
                kd["marked"] = bool(kd.get("marked") or d.get("marked"))
                if kd.get("mesh") in (None, "", "-") and d.get("mesh") not in (None, "", "-"):
                    kd["mesh"] = d.get("mesh")
                sessions = list(kd.get("source_sessions") or [])
                if stag not in sessions:
                    sessions.append(stag)
                kd["source_sessions"] = sessions

        for u, v, ed in src.edges(data=True):
            if _is_community_node(u, src.nodes.get(u)) or _is_community_node(v, src.nodes.get(v)):
                continue
            if ed.get("type") == "community":
                continue
            if not G_merged.has_node(u) or not G_merged.has_node(v):
                continue
            if not G_merged.has_edge(u, v):
                G_merged.add_edge(
                    u,
                    v,
                    type=ed.get("type") or ("semantic" if ed.get("edge_type") == "semantic" else "node"),
                    relations=_merge_per_pmid_dict({}, ed.get("relations") or {}),
                    confidences=_merge_per_pmid_dict({}, ed.get("confidences") or {}),
                    evidences=_merge_per_pmid_dict({}, ed.get("evidences") or {}),
                    mechanism_events=_merge_per_pmid_dict({}, ed.get("mechanism_events") or {}),
                    claims=_merge_per_pmid_dict({}, ed.get("claims") or {}),
                    source_id=ed.get("source_id"),
                    source_sessions=[stag],
                )
            else:
                ted = G_merged.edges[u, v]
                if ed.get("type") == "semantic":
                    ted["type"] = "semantic"
                if ted.get("source_id") is None and ed.get("source_id") is not None:
                    ted["source_id"] = ed.get("source_id")
                for field in ("relations", "confidences", "evidences", "mechanism_events", "claims"):
                    ted[field] = _merge_per_pmid_dict(ted.get(field) or {}, ed.get(field) or {})
                sessions = list(ted.get("source_sessions") or [])
                if stag not in sessions:
                    sessions.append(stag)
                ted["source_sessions"] = sessions

    clean_query = " ".join(str(joined_query or "").split()).strip() or " + ".join(source_queries) or "Joined Network"
    resolved_lang = language or _infer_lang_fallback(clean_query)

    G_merged.graph.update(
        {
            "query": clean_query,
            "question": clean_query,
            "language": resolved_lang,
            "input_type": "joined",
            "edge_method": "semantic" if has_semantic else "co-occurrence",
            "weighting_method": weighting_method or "freq",
            "max_edges": 0,
            "is_community": False,
            "graph_schema_version": 2,
            "ner_schema_version": ner_schema_version or "pubtator-go-hpo-kegg-reactome-v1",
            "pmid_title": pmid_title,
            "pmid_abstract": pmid_abstract,
            "pmid_metadata": pmid_metadata,
            "merge_duplicates": merge_duplicate_nodes(G_merged) if mode != "supplement" else {},
            "build_provenance": {
                "user_query": clean_query,
                "pubtator_query": (
                    " | ".join(pubtator_queries)
                    if pubtator_queries
                    else (" | ".join(source_queries) if source_queries else clean_query)
                ),
                **({"inferred_query": " | ".join(inferred_queries)} if inferred_queries else {}),
                "source_queries": source_queries,
                "joined_from": joined_from,
                "join_mode": mode,
                "total_articles": len(pmid_title),
            },
        }
    )

    # Finalize node counts & shared-core provenance flags after duplicate node merging
    shared_nodes: set = set()
    for n, d in G_merged.nodes(data=True):
        pmids = _normalize_pmids(d.get("pmids"))
        d["pmids"] = pmids
        d["num_articles"] = len(pmids)
        d["weighted_num_articles"] = float(len(pmids))
        sessions = list(dict.fromkeys(d.get("source_sessions") or []))
        d["source_sessions"] = sessions
        is_shared = len(sessions) >= 2
        d["is_shared_core"] = is_shared
        if is_shared:
            shared_nodes.add(n)

    for u, v, ed in G_merged.edges(data=True):
        rels = ed.get("relations") or {}
        rel_pmids = {str(p) for p in rels.keys()}
        n_rel = max(len(rel_pmids), 1 if rels else 0)
        ed["num_relations"] = n_rel
        ed["num_comention_articles"] = len(rel_pmids)
        ed["weighted_num_relations"] = float(n_rel)
        ed["edge_weight"] = float(max(n_rel, 1))
        ed["edge_width"] = float(max(1.0, min(8.0, 1.0 + math.log1p(n_rel) * 1.5)))
        sessions = list(dict.fromkeys(ed.get("source_sessions") or []))
        ed["source_sessions"] = sessions
        ed["is_shared_core"] = len(sessions) >= 2

    if mode == "shared" and len(shared_nodes) >= 2:
        keep_nodes = set(shared_nodes)
        for n in list(G_merged.nodes):
            if n in keep_nodes:
                continue
            shared_nbrs = sum(1 for nb in G_merged.neighbors(n) if nb in shared_nodes)
            if shared_nbrs >= 2:
                keep_nodes.add(n)
        kept = G_merged.subgraph(keep_nodes).copy()
        kept.graph.update(G_merged.graph)
        G_merged = kept

    annotate_evidence_ranks(G_merged)

    anchors = find_question_anchors(G_merged)
    positions = radial_layout(G_merged, anchors) if anchors else {}
    total_n = max(G_merged.number_of_nodes(), 1)
    for idx, (n, d) in enumerate(G_merged.nodes(data=True)):
        d["_id"] = generate_stable_id(f"node_{n}")
        if n in positions:
            d["pos"] = positions[n]
        else:
            angle = 2 * math.pi * idx / total_n
            d["pos"] = (320.0 * math.cos(angle), 320.0 * math.sin(angle))

    for u, v, ed in G_merged.edges(data=True):
        ed["_id"] = generate_stable_id(f"edge_{u}_{v}")

    stats = {
        "articles": len(pmid_title),
        "nodes": G_merged.number_of_nodes(),
        "edges": G_merged.number_of_edges(),
        "shared_nodes": sum(1 for _, d in G_merged.nodes(data=True) if d.get("is_shared_core")),
        "shared_edges": sum(1 for _, _, ed in G_merged.edges(data=True) if ed.get("is_shared_core")),
        "source_count": len(graphs),
    }
    return G_merged, stats
