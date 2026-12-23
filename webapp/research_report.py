"""Session-local transcript, immutable supplement snapshots and offline reports."""

from datetime import datetime, timezone
import gzip
import json
import logging
import uuid
from pathlib import Path

from netmedex.cytoscape_js import _extract_primary_relation
from netmedex.edge_direction import edge_source_node
from netmedex.relation_types import is_directional_relation
from webapp.timeline import assertions, conversation_evolution, evidence_rounds

ARCHIVE = "chat_versions.json.gz"


DISCOVERY = "discovery_reviews.json"


def discovery_records(path):
    file = Path(path).with_name(DISCOVERY)
    try:
        return json.loads(file.read_text(encoding="utf8"))
    except FileNotFoundError:
        return []


def save_discovery(path, data, screen, revision):
    """Keep review notes out of conversation memory and the retrieval index."""
    from netmedex.discovery import report_text
    from webapp.chat_scope import history_transaction, read_chat_scope

    text = report_text(data, screen)
    stamp = datetime.now(timezone.utc).isoformat(timespec="minutes")
    with history_transaction(path):
        if read_chat_scope(path).get("revision") != revision:
            return
        notes = discovery_records(path)
        if any(note["text"] == text for note in notes):
            return
        notes.append(dict(title=f"Discovery · {stamp} · {' → '.join(data['names'])}", text=text))
        target = Path(path).with_name(DISCOVERY)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(notes, ensure_ascii=False), encoding="utf8")
        tmp.replace(target)


def records(path):
    file = Path(path).with_name("chat_history.json")
    if not file.exists():
        return []
    try:
        data = json.loads(file.read_text(encoding="utf8"))
        return [
            m
            for m in data.get("full_history") or data.get("history") or []
            if m.get("role") in ("assistant", "user") and m.get("content")
        ]
    except (ValueError, OSError, AttributeError):
        logging.exception("Unable to read saved conversation")
        return []


def compact(graph):
    def citations(data):
        return sorted(
            {str(p) for p in data.get("pmids") or data.get("relations") or [] if str(p).isdigit()}
        )

    nodes = [
        {
            "id": str(n),
            "alias": str(d.get("_id") or n),
            "label": str(d.get("name") or n),
            "kind": d.get("type") or "Other",
            "pmids": citations(d),
        }
        for n, d in graph.nodes(data=True)
    ]
    edges = []
    for a, b, d in graph.edges(data=True):
        label = (
            _extract_primary_relation(d)[0]
            if d.get("relations") or d.get("confidences")
            else "unspecified"
        )
        start = edge_source_node(graph, a, b, d) if is_directional_relation(label) else None
        claims = sorted(assertions(d))
        kinds = {row[1] for row in claims}
        directions = {(x, y) for _, _, x, y in claims if x and y}
        if len(kinds) > 1 or len(directions) > 1 or d.get("expansion") == "conflict":
            label, start = "mixed", None
        elif directions:
            x, y = next(iter(directions))
            start = (a if str(a) == x else b) if {x, y} == {str(a), str(b)} else None
            label = next(iter(kinds))
        if start == b:
            a, b = b, a
        edges.append(
            {
                "source": str(a),
                "target": str(b),
                "label": label,
                "directed": int(start is not None),
                "claims": claims if label == "mixed" else [],
                "expansion": d.get("expansion") or "",
                "pmids": citations(d),
            }
        )
    return {"nodes": nodes, "edges": edges, "round": len(graph.graph.get("supplement_rounds", []))}


def versions(path, messages):
    file = Path(path).with_name(ARCHIVE)
    ids = {m.get("msg_id") for m in messages if m.get("msg_id")}
    if not file.exists() or not ids:
        return []
    with gzip.open(file, "rt", encoding="utf8") as stream:
        return [item for item in json.load(stream) if ids.intersection(item["ids"])]


def inherit(parent_path, child_path, parent):
    """Copy one atomic generation. Never inherit the retrieval scope or live cache."""
    notes = discovery_records(parent_path)
    if notes:
        Path(child_path).with_name(DISCOVERY).write_text(json.dumps(notes), encoding="utf8")
    source = Path(parent_path).with_name("chat_history.json")
    if not source.exists():
        return
    try:
        data = json.loads(source.read_bytes())
    except FileNotFoundError:
        return
    messages = data.get("full_history") or data.get("history") or []
    if not messages:
        return
    for message in messages:
        if not message.get("msg_id"):
            message["msg_id"] = f"msg-{uuid.uuid4().hex}"
    archive = versions(parent_path, messages)
    known = {key for item in archive for key in item["ids"]}
    ids = [m["msg_id"] for m in messages if m.get("msg_id") and m["msg_id"] not in known]
    if ids:
        archive.append({"ids": ids, "graph": compact(parent)})
    with gzip.open(Path(child_path).with_name(ARCHIVE), "wt", encoding="utf8") as stream:
        json.dump(archive, stream, ensure_ascii=False)
    Path(child_path).with_name(source.name).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf8"
    )


def report_html(path, graph):
    messages = records(path)
    archive = versions(path, messages)
    index = {key: i for i, v in enumerate(archive) for key in v["ids"]}
    graphs = [v["graph"] for v in archive] + [compact(graph)]
    turns = []
    for m in messages:
        snap = m.get("view_snapshot") or {}
        state = snap.get("state") if isinstance(snap, dict) else None
        turns.append(
            {
                "role": m["role"],
                "turn_context": m.get("turn_context"),
                "text": m.get("full_content") or m["content"],
                "time": m.get("timestamp"),
                "version": index.get(m.get("msg_id"), len(archive)),
                "state": state,
                "paths": m.get("paths") or [],
            }
        )
    query_text = (
        (graph.graph.get("build_provenance") or {}).get("user_query")
        or graph.graph.get("query") or graph.graph.get("question") or ""
    )
    from webapp.chat_language import infer_display_language

    lang_sample = query_text or next((m["text"] for m in turns if m["role"] == "user"), "")
    display_language = infer_display_language(lang_sample) if lang_sample else "English"
    payload = {
        "language": display_language,
        "sources": (graph.graph.get("build_provenance") or {}).get("source_queries", []),
        "rounds": [dict(r, new_articles=len(r["pmids"])) for r in evidence_rounds(graph.graph)],
        "query": query_text,
        "graphs": graphs,
        "turns": turns,
        "discoveries": discovery_records(path),
        "evolution": list(conversation_evolution(messages, archive, graphs[-1]["round"])),
    }
    root = Path(__file__).resolve().parent
    library = (root.parent / "netmedex/vendor/cytoscape.min.js").read_text(encoding="utf8")
    template = (root / "research_report.html").read_text(encoding="utf8")
    return template.replace("/*CYTOSCAPE*/", library).replace(
        "/*REPORT*/",
        json.dumps(payload, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c"),
    )
