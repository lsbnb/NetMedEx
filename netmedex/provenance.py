"""Build provenance: how a graph was made, stored in the graph file itself.

``graph.graph["build_provenance"]`` travels with the ``.pkl`` (and is written to
the XGMML network attributes and the HTML export header), so a saved graph can
be reproduced and described in a Methods section without the original session.
API keys and other credentials are never recorded.
"""

from __future__ import annotations

import datetime as _dt
import importlib.metadata
import re
from pathlib import Path

PROVENANCE_KEY = "build_provenance"

SOURCE_LABELS = {"api": "PubTator3 API", "file": "PubTator file", "graph_file": "Graph file (.pkl)"}
INPUT_TYPE_LABELS = {
    "query": "Text search",
    "gene_list": "Gene list (OR query)",
    "pmids": "PMID list",
    "pmid_file": "PMID file",
}
SORT_LABELS = {"score": "Relevance", "date": "Recency"}
EDGE_METHOD_LABELS = {
    "semantic": "Semantic Analysis (LLM)",
    "co-occurrence": "Co-occurrence",
    "relation": "BioREx relations only",
}
WEIGHTING_LABELS = {"freq": "Frequency", "npmi": "NPMI"}
NODE_FILTER_LABELS = {"all": "All annotations", "mesh": "MeSH terms only", "relation": "BioREx relation entities"}


def netmedex_version() -> str:
    """Version from pyproject.toml when running from a checkout (an editable
    install's metadata can be stale), else the installed package metadata."""
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    try:
        match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M)
        if match:
            return match.group(1)
    except OSError:
        pass
    try:
        return importlib.metadata.version("netmedex")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def record_provenance(graph, **params) -> dict:
    """Store build parameters on ``graph.graph`` (None values are dropped)."""
    record = {
        "netmedex_version": netmedex_version(),
        "created_at": _dt.datetime.now(_dt.UTC).replace(microsecond=0).isoformat(),
    }
    record.update({k: v for k, v in params.items() if v is not None and v != ""})
    graph.graph[PROVENANCE_KEY] = record
    return record


def infer_weighting_method(graph) -> str | None:
    """Recover the weighting method of a graph that did not record it.

    The build stores ``edge_weight`` as either ``weighted_num_relations`` scaled so
    the strongest edge is at most MAX_EDGE_WIDTH ("freq") or ``npmi`` *
    MAX_EDGE_WIDTH ("npmi") -- see PubTatorGraphBuilder.recalculate_edge_weights.
    Returns the method that reproduces (almost) every stored weight, or None when
    the weights fit neither or both.
    """
    from netmedex.graph import MAX_EDGE_WIDTH

    edges = [d for *_, d in graph.edges(data=True) if isinstance(d.get("edge_weight"), int | float)]
    if not edges:
        return None
    freq_values = [d["weighted_num_relations"] for d in edges if isinstance(d.get("weighted_num_relations"), int | float)]
    max_freq = max(freq_values, default=0)
    freq_scale = min(MAX_EDGE_WIDTH / max_freq, 1) if max_freq > 0 else 1

    def share(expected):
        hits = 0
        for d in edges:
            value = expected(d)
            if value is not None and abs(d["edge_weight"] - round(max(value, 0.0), 2)) < 0.011:
                hits += 1
        return hits / len(edges)

    def freq(d):
        v = d.get("weighted_num_relations")
        return v * freq_scale if isinstance(v, int | float) else None

    def npmi(d):
        v = d.get("npmi")
        return v * MAX_EDGE_WIDTH if isinstance(v, int | float) else None

    fits = {m for m, f in (("freq", freq), ("npmi", npmi)) if share(f) >= 0.95}
    return fits.pop() if len(fits) == 1 else None


def get_provenance(graph_attrs: dict, graph=None) -> dict:
    """Provenance of a graph, falling back to the few fields that graphs built
    before provenance recording already carried. With ``graph``, a missing
    weighting method is inferred from the stored edge weights."""
    record = dict(graph_attrs.get(PROVENANCE_KEY) or {})
    if not record:
        record["legacy"] = True
        for key in ("edge_method", "weighting_method", "input_type"):
            if graph_attrs.get(key):
                record[key] = graph_attrs[key]
        if graph_attrs.get("query"):
            record["user_query"] = graph_attrs["query"]
        if graph_attrs.get("language"):
            record["query_language"] = graph_attrs["language"]
    if not record.get("weighting_method") and graph is not None:
        inferred = infer_weighting_method(graph)
        if inferred:
            record["weighting_method"] = inferred
            record["weighting_inferred"] = True
    topic_nodes = graph_attrs.get("npmi_topic_nodes")
    if topic_nodes and "npmi_topic_nodes" not in record:
        record["npmi_topic_nodes"] = topic_nodes
    articles = graph_attrs.get("pmid_title")
    if "num_articles" not in record and isinstance(articles, dict):
        record["num_articles"] = len(articles)
    return record


def _yes_no(value) -> str:
    return "Yes" if value else "No"


LLM_QUERY_USES = ("AI search", "query translation")


def query_rows(record: dict) -> list[tuple[str, str]]:
    """Rows for the user's question and the query sent to PubTator3, labelled by
    where the query came from (LLM conversion, file header, LLM inference)."""
    rows = []
    question = record.get("user_query")
    sent = record.get("pubtator_query")
    from_header = record.get("query_origin") == "file header"
    if question:
        rows.append(("Original question" + (" (file header)" if from_header else ""), str(question)))
    if sent:
        converted_by_llm = any(u in str(record.get("llm_used_for") or "") for u in LLM_QUERY_USES)
        if question and sent.strip() == str(question).strip():
            rows.append(("Query sent to PubTator3", "(same as the original question)"))
        elif converted_by_llm:
            rows.append(("LLM-converted query", str(sent)))
        else:
            rows.append(("Query sent to PubTator3" + (" (file header)" if from_header else ""), str(sent)))
    if record.get("inferred_query"):
        basis = record.get("inferred_from_articles")
        note = f" (inferred from {basis} articles; for reference only)" if basis else " (for reference only)"
        rows.append(("LLM-inferred query", str(record["inferred_query"]) + note))
    if record.get("top_entities"):
        rows.append(("Main entities (no query recorded)", str(record["top_entities"])))
    return rows


def provenance_rows(record: dict) -> list[tuple[str, str]]:
    """Human-readable (label, value) rows, in reading order."""
    rows: list[tuple[str, str]] = []

    def add(label, value):
        if value is not None and value != "":
            rows.append((label, str(value)))

    # The question and the query actually used come first: they are what a
    # reader needs to interpret or re-run the graph.
    rows.extend(query_rows(record))
    source = record.get("source")
    add("Data source", SOURCE_LABELS.get(source, source))
    if record.get("pubtator_filename"):
        add("PubTator file", record["pubtator_filename"])
    add("Input type", INPUT_TYPE_LABELS.get(record.get("input_type"), record.get("input_type")))
    if record.get("num_input_pmids") is not None:
        add("Input PMIDs", record["num_input_pmids"])
    if "ai_search" in record:
        add("AI search (boolean query)", _yes_no(record["ai_search"]))
    if record.get("query_language") and record["query_language"].lower() not in ("en", "english"):
        add("Query language", record["query_language"])
    if source == "api":
        add("Sort", SORT_LABELS.get(record.get("sort_by"), record.get("sort_by")))
        add("Max articles", record.get("max_articles"))
    for key, label in (("full_text", "Full text"), ("use_mesh", "MeSH vocabulary"), ("fetch_citations", "Citation counts")):
        if key in record:
            add(label, _yes_no(record[key]))
    add("Node filter", NODE_FILTER_LABELS.get(record.get("node_type"), record.get("node_type")))
    add("Edge construction", EDGE_METHOD_LABELS.get(record.get("edge_method"), record.get("edge_method")))
    if record.get("edge_method") == "semantic":
        add("Semantic threshold", record.get("semantic_threshold"))
    if record.get("llm_model"):
        provider = record.get("llm_provider")
        model = f"{record['llm_model']} ({provider})" if provider else record["llm_model"]
        add("LLM", f"{model}, used for {record['llm_used_for']}" if record.get("llm_used_for") else model)
    if "relation_verification" in record:
        verifier = record.get("verifier_model")
        value = _yes_no(record["relation_verification"])
        add("Relation verification", f"{value} ({verifier})" if record["relation_verification"] and verifier else value)
    if "normalization" in record:
        add("SapBERT normalization", _yes_no(record["normalization"]))
    weighting = WEIGHTING_LABELS.get(record.get("weighting_method"), record.get("weighting_method"))
    if weighting and record.get("weighting_inferred"):
        weighting += " (inferred from edge weights)"
    add("Weighting", weighting)
    topic_nodes = record.get("npmi_topic_nodes")
    if topic_nodes:
        names = ", ".join(f"{t['name']} ({t['share']:.0%} of articles)" for t in topic_nodes[:5])
        more = f" and {len(topic_nodes) - 5} more" if len(topic_nodes) > 5 else ""
        add("NPMI topic nodes", f"{names}{more}; their edges use relative co-mention instead of NPMI")
    add("Network profile", record.get("network_profile"))
    counts = [
        f"{record[k]} {label}"
        for k, label in (("num_articles", "articles"), ("num_nodes", "nodes"), ("num_edges", "edges"))
        if record.get(k) is not None
    ]
    if counts:
        add("Built with", ", ".join(counts))
    add("Interface", record.get("interface"))
    add("NetMedEx version", record.get("netmedex_version"))
    add("Created (UTC)", record.get("created_at"))
    return rows


def provenance_text(record: dict) -> str:
    """Plain-text block (one ``label: value`` per line) for copying or file headers."""
    lines = ["NetMedEx graph provenance"]
    if record.get("legacy"):
        lines.append("(graph built before provenance recording; only partial settings are known)")
    lines += [f"{label}: {value}" for label, value in provenance_rows(record)]
    return "\n".join(lines)


def top_entity_names(graph, n: int = 15) -> list[str]:
    """Most-mentioned entity names (by article count), for describing a graph
    whose query is unknown."""
    scored = []
    for node, data in graph.nodes(data=True):
        if str(node).startswith("c") and str(node)[1:].isdigit():
            continue  # community node
        count = data.get("num_articles")
        if count is None:
            count = len(data.get("pmids") or [])
        scored.append((-int(count or 0), str(data.get("name") or node)))
    seen, names = set(), []
    for _, name in sorted(scored):
        if name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
        if len(names) >= n:
            break
    return names
