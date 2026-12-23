"""Local, supplemental PubTator evidence for already connected graph nodes."""

import gzip
import json
import os
from collections import defaultdict
from functools import lru_cache
from pathlib import Path


def read_corpus(path, eligible=None):
    """Index exact, typed identifiers. Never merge by surface form or accession."""
    path = Path(path)
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as stream:
        raw = json.load(stream)
    if not isinstance(raw, list | dict):
        raise ValueError("Expected BioC collection")
    docs = raw if isinstance(raw, list) else raw.get("PubTator3", raw.get("documents"))
    if not isinstance(docs, list):
        raise ValueError("Expected PubTator3 or BioC documents")
    index = defaultdict(set)
    for doc in docs:
        pid = str(doc.get("id", ""))
        if not pid.isdecimal() or (eligible is not None and pid not in eligible):
            continue
        for passage in doc.get("passages", []):
            for annotation in passage.get("annotations", []):
                meta = annotation.get("infons") or {}
                kind = meta.get("type")
                key = str(meta.get("identifier") or "")
                if (
                    kind not in {"Gene", "Chemical", "Disease", "Protein"}
                    or meta.get("valid") is False
                ):
                    continue
                if not key or key in {"-", "-1"} or any(c in key for c in ";,| "):
                    continue
                index[key + "_" + kind].add(pid)
    return dict(index)


def session_pmids(graph, article_id):
    """Exclude each session paper across all nodes, including abstract/chunk variants."""
    existing = set()
    for field in ("pmid_title", "pmid_abstract", "pmid_metadata"):
        existing.update(map(article_id, graph.graph.get(field) or ()))
    for _, data in graph.nodes(data=True):
        existing.update(map(article_id, data.get("pmids") or ()))
    for _, _, edge in graph.edges(data=True):
        existing.update(map(article_id, edge.get("relations") or ()))
        existing.update(map(article_id, edge.get("pmids") or ()))
    return existing


def outside_graph(graph, index, article_id):
    existing = session_pmids(graph, article_id)
    return {n: index[n] - existing for n in graph if n in index}


@lru_cache(maxsize=1)
def _load(path, mtime, size):
    return read_corpus(path)


def configured_corpus():
    """Read only a server-configured public literature file. No client file paths."""
    location = os.environ.get("NETMEDEX_PATH_CORPUS", "").strip()
    if not location:
        return None, ""
    try:
        path = Path(location).resolve()
        stat = path.stat()
        index = _load(path, stat.st_mtime_ns, stat.st_size)
        if index:
            return index, ""
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        pass
    return None, "Supplemental literature unavailable. Only session evidence was used."
