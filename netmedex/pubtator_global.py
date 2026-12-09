"""How often two entities co-occur across all of PubMed (PubTator3), for selected paths.

A graph built from a few hundred abstracts shows "A and C are not linked" for pairs that the
wider literature has studied in hundreds of papers (evaluation/nov2026/discovery_p1: 239 of 240
random unlinked pairs were already co-mentioned before 2022). This lookup separates "not linked
in this collection" from "never studied together".

Two PubTator3 calls per pair (co-mention count, extracted-relation count) plus one autocomplete
per entity to find its PubTator accession (e.g. ``@GENE_MIR107``). Everything is cached in
process, bounded by a short timeout, and any failure returns None so chat never waits on or
breaks because of NCBI. Disable with NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE=1.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import requests

logger = logging.getLogger(__name__)

API = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api"
TIMEOUT_S = 6.0
TOTAL_BUDGET_S = 8.0
MAX_PAIRS = 10

_lock = threading.Lock()
_accession_cache: dict[tuple[str, str], str | None] = {}
_pair_cache: dict[tuple[str, str], dict | None] = {}


def enabled() -> bool:
    return os.getenv("NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE", "").strip().lower() not in {"1", "true", "yes"}


def _get_json(path: str, params: dict):
    r = requests.get(f"{API}{path}", params=params, timeout=TIMEOUT_S,
                     headers={"User-Agent": "NetMedEx"})
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("detail"):
        raise RuntimeError(str(data["detail"]))
    return data


def _db_id(node_id: str, data: dict) -> str:
    """PubTator concept id of a graph node: 'D000544' for MESH:D000544, '406901' for a gene."""
    mesh = str(data.get("mesh") or "").strip()
    if not mesh:
        mesh = str(node_id).rsplit("_", 1)[0]
    return mesh.split(":", 1)[-1] if mesh.upper().startswith("MESH:") else mesh


MAX_NAME_TRIES = 4


def _names_to_try(data: dict) -> list[str]:
    names = [str(data.get("name") or "").strip()]
    names += [str(a).strip() for a in (data.get("aliases") or [])]
    out: list[str] = []
    for n in names:
        if n and n.lower() not in {o.lower() for o in out}:
            out.append(n)
    return out[:MAX_NAME_TRIES]


def accession_for(node_id: str, data: dict) -> str | None:
    """``@TYPE_Name`` token PubTator3 search needs, found by autocomplete on the node name (then
    its aliases) and accepted only when the concept id matches, never a similar-named entity.
    Search by raw MeSH id works alone but PubTator3 rejects it inside AND / relation queries."""
    if data.get("accession"):
        return str(data["accession"])
    db_id = _db_id(node_id, data)
    names = _names_to_try(data)
    if not names or not db_id:
        return None
    key = (names[0].lower(), db_id)
    with _lock:
        if key in _accession_cache:
            return _accession_cache[key]
    accession = None
    try:
        for name in names:
            for item in _get_json("/entity/autocomplete/", {"query": name}) or []:
                if str(item.get("db_id") or "") == db_id and item.get("_id"):
                    accession = str(item["_id"])
                    break
            if accession:
                break
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        logger.info("PubTator3 autocomplete failed for %s: %s", names[0], exc)
        return None
    with _lock:
        _accession_cache[key] = accession
    return accession


def pair_counts(acc_a: str, acc_c: str) -> dict | None:
    """{'co_mentions': n, 'relations': n} across PubTator3 (abstracts and PMC full text)."""
    key = tuple(sorted((acc_a, acc_c)))
    with _lock:
        if key in _pair_cache:
            return _pair_cache[key]
    def count(text: str) -> int:
        return int(_get_json("/search/", {"text": text, "page": 1}).get("count") or 0)

    try:
        # Each search takes ~3 s on PubTator3; run the two at once.
        with ThreadPoolExecutor(max_workers=2) as pool:
            co_f = pool.submit(count, f"{acc_a} AND {acc_c}")
            rel_f = pool.submit(count, f"relations:ANY|{acc_a}|{acc_c}")
            out = {"co_mentions": co_f.result(), "relations": rel_f.result()}
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        logger.info("PubTator3 co-mention lookup failed for %s / %s: %s", acc_a, acc_c, exc)
        return None
    with _lock:
        _pair_cache[key] = out
    return out


def endpoint_counts(graph, pairs: list[tuple]) -> dict[tuple, dict]:
    """Counts for up to MAX_PAIRS (node_a, node_c) pairs within TOTAL_BUDGET_S: every endpoint's
    accession is resolved in parallel first, then every pair's counts. Pairs that fail or run
    out of time are simply absent from the result."""
    if not enabled():
        return {}
    todo = list(dict.fromkeys(tuple(p) for p in pairs))[:MAX_PAIRS]
    if not todo:
        return {}
    deadline = time.monotonic() + TOTAL_BUDGET_S
    nodes = list(dict.fromkeys(n for pair in todo for n in pair))
    pool = ThreadPoolExecutor(max_workers=8)
    results: dict[tuple, dict] = {}
    try:
        acc_futures = {n: pool.submit(accession_for, str(n), graph.nodes[n]) for n in nodes}
        wait(list(acc_futures.values()), timeout=max(0.0, deadline - time.monotonic()))
        accessions = {
            n: f.result() for n, f in acc_futures.items() if f.done() and not f.exception()
        }
        pair_futures = {}
        for a, c in todo:
            if accessions.get(a) and accessions.get(c):
                pair_futures[(a, c)] = pool.submit(pair_counts, accessions[a], accessions[c])
        wait(list(pair_futures.values()), timeout=max(0.0, deadline - time.monotonic()))
        for pair, f in pair_futures.items():
            if f.done() and not f.exception() and f.result() is not None:
                results[pair] = f.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return results
