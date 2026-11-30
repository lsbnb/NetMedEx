"""Dictionary-gated HGNC / NCBI Gene NER gap-fill.

PubTator3's upstream Gene NER occasionally misses key approved human gene symbols
(e.g., ``METTL3`` in PMID 35070958), breaking central mechanistic chains like
``DNMT3a/b -> METTL3 -> Let-7b``.

This module closes that gap deterministically and without LLM hallucinations:
- Uses the bundled official HGNC approved symbol -> NCBI Entrez Gene ID table
  (``netmedex/data/gene_terms.json``, built by ``scripts/build_gene_terms.py``).
- Matches **case-sensitively** against exact uppercase HGNC symbols only.
- **Gap-fill only**: skips any character span or Entrez Gene ID already annotated
  by PubTator3 in the same article, and excludes common English words / ambiguous
  short acronyms / typos (e.g. ``MAKP1``).
- Emits standard ``PubTatorAnnotation(type="Gene", mesh=entrez_id)`` so gap-filled
  nodes receive the exact same ``{entrez_id}_Gene`` ID format as PubTator3 and
  merge seamlessly across articles.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Sequence

from netmedex.pubtator_data import PubTatorAnnotation

_DATA_PATH = Path(__file__).parent / "data" / "gene_terms.json"
# Match standalone uppercase-starting gene symbols (e.g. METTL3, DNMT3A, STAT3, EGFR, YTHDF1)
_GENE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9-]{2,15})(?![A-Za-z0-9_])")
# Skip clinical trial IDs (NCT01234567), database prefixes, or pure roman numerals
_SKIP_TOKEN_RE = re.compile(r"^(?:NCT\d+|PMID\d*|PMC\d+|MESH|CVCL|[IVXLCDM]{3,})$")


@lru_cache(maxsize=1)
def _load_gene_index() -> dict[str, tuple[str, str]]:
    if not _DATA_PATH.exists():
        return {}
    with _DATA_PATH.open(encoding="utf-8") as handle:
        raw = json.load(handle)
    return {k: (str(v[0]), str(v[1])) for k, v in raw.items() if isinstance(v, list) and len(v) >= 2}


@lru_cache(maxsize=1)
def _load_entrez_to_symbol() -> dict[str, str]:
    """Reverse map: NCBI Entrez Gene ID -> official approved HGNC symbol (e.g. '56339' -> 'METTL3')."""
    return {entrez: sym for sym, (entrez, _) in _load_gene_index().items()}


def canonical_gene_symbol_for_entrez(entrez_id: str | None) -> str | None:
    """Return official HGNC symbol for an Entrez Gene ID if known (e.g. '56339' -> 'METTL3')."""
    if not entrez_id:
        return None
    return _load_entrez_to_symbol().get(str(entrez_id).strip())


def find_gene_annotations(
    pmid: str,
    title: str,
    abstract: str | None,
    existing_annotations: Sequence[PubTatorAnnotation] | None = None,
) -> list[PubTatorAnnotation]:
    """Scan title+abstract for approved HGNC human gene symbols missed by PubTator3.

    Returns synthetic ``PubTatorAnnotation`` objects with ``type="Gene"`` and
    ``mesh=<entrez_id>`` only for genes NOT already covered by ``existing_annotations``.
    """
    index = _load_gene_index()
    if not index:
        return []

    existing_gene_ids: set[str] = set()
    existing_spans: list[tuple[int, int]] = []
    for ann in existing_annotations or ():
        if getattr(ann, "start", None) is not None and getattr(ann, "end", None) is not None:
            existing_spans.append((int(ann.start), int(ann.end)))
        if getattr(ann, "type", "") == "Gene" and getattr(ann, "mesh", None):
            for gid in str(ann.mesh).split(";"):
                gid_s = gid.strip()
                if gid_s and gid_s != "-":
                    existing_gene_ids.add(gid_s)

    text = f"{title or ''} {abstract or ''}"
    annotations: list[PubTatorAnnotation] = []
    matched_gene_ids: set[str] = set()

    for match in _GENE_TOKEN_RE.finditer(text):
        token = match.group(1)
        if _SKIP_TOKEN_RE.match(token):
            continue
        hit = index.get(token)
        if not hit:
            continue
        entrez_id, canonical_symbol = hit
        if entrez_id in existing_gene_ids:
            continue
        start, end = match.start(1), match.end(1)
        if any(not (end <= s or start >= e) for s, e in existing_spans):
            continue
        if entrez_id in matched_gene_ids:
            continue
        matched_gene_ids.add(entrez_id)
        annotations.append(
            PubTatorAnnotation(
                pmid=pmid,
                start=start,
                end=end,
                name=token,
                identifier_name=canonical_symbol,
                type="Gene",
                mesh=entrez_id,
            )
        )

    return annotations
