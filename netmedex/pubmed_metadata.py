"""Batch PubMed bibliography metadata fetcher (publication date, journal, DOI, authors).

PubTator3's plain-text export format omits publication dates and journal names,
leaving ``G.graph["pmid_metadata"][pmid]["date"]`` as ``None``. Fetching via
NCBI E-utilities ``esummary.fcgi`` fills up to 200 PMIDs in a single ~0.4s HTTP
request, unlocking year-aware Graph RAG weighting, citation age normalization,
and complete RIS/Chat bibliography display.
"""
from __future__ import annotations

import logging
import os
import re

import requests

logger = logging.getLogger(__name__)

_ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
_NUMERIC_PMID_RE = re.compile(r"^\d{1,10}$")
_BATCH_SIZE = 200


_REVIEW_PUBTYPES = (
    "review",
    "systematic review",
    "meta-analysis",
    "editorial",
    "comment",
    "letter",
    "news",
    "published erratum",
)
_CLINICAL_PUBTYPES = (
    "clinical trial",
    "randomized controlled trial",
    "controlled clinical trial",
    "clinical study",
    "observational study",
    "multicenter study",
    "case reports",
    "comparative study",
)


def classify_study_category(pubtypes: list[str] | None) -> tuple[str, bool]:
    """Classify PubMed ``pubtype`` tags into ``(study_category, is_review)``."""
    lowered = [str(pt).strip().lower() for pt in (pubtypes or []) if pt]
    if any(any(tok in pt for tok in _REVIEW_PUBTYPES) for pt in lowered):
        return "Review", True
    if any(any(tok in pt for tok in _CLINICAL_PUBTYPES) for pt in lowered):
        return "Clinical Study", False
    return "Original Research", False


def fetch_pubmed_metadata(
    pmids: list[str],
    timeout: float = 8.0,
) -> dict[str, dict]:
    """Fetch publication date, journal, volume, issue, pages, DOI, and authors
    for a list of PubMed IDs using NCBI ESummary.

    Fail-open: network errors, timeouts, or malformed responses are logged and
    skipped so graph construction never fails offline.
    """
    valid_pmids = [str(p).strip() for p in pmids if _NUMERIC_PMID_RE.match(str(p).strip())]
    if not valid_pmids:
        return {}

    # Deduplicate preserving order
    unique_pmids = list(dict.fromkeys(valid_pmids))
    results: dict[str, dict] = {}
    api_key = os.getenv("NCBI_API_KEY", "").strip()

    for i in range(0, len(unique_pmids), _BATCH_SIZE):
        batch = unique_pmids[i : i + _BATCH_SIZE]
        params = {
            "db": "pubmed",
            "retmode": "json",
            "id": ",".join(batch),
        }
        if api_key:
            params["api_key"] = api_key
        try:
            resp = requests.get(_ESUMMARY_URL, params=params, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            logger.warning(f"PubMed ESummary metadata fetch skipped ({len(batch)} PMIDs): {exc}")
            continue

        result_block = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result_block, dict):
            continue

        for pmid in batch:
            item = result_block.get(pmid)
            if not isinstance(item, dict) or "error" in item:
                continue
            doi = None
            for aid in item.get("articleids") or []:
                if isinstance(aid, dict) and aid.get("idtype") == "doi" and aid.get("value"):
                    doi = str(aid["value"]).strip()
                    break
            authors = [
                str(a["name"]).strip()
                for a in (item.get("authors") or [])
                if isinstance(a, dict) and a.get("name")
            ]
            pubdate = str(item.get("pubdate") or item.get("epubdate") or "").strip() or None
            journal = str(item.get("fulljournalname") or item.get("source") or "").strip() or None
            pubtypes = [str(pt).strip() for pt in (item.get("pubtype") or []) if pt]
            study_category, is_review = classify_study_category(pubtypes)
            results[pmid] = {
                "date": pubdate,
                "journal": journal,
                "doi": doi,
                "volume": str(item.get("volume") or "").strip() or None,
                "issue": str(item.get("issue") or "").strip() or None,
                "pages": str(item.get("pages") or "").strip() or None,
                "authors": authors or None,
                "pubtypes": pubtypes or None,
                "study_category": study_category,
                "is_review": is_review,
            }

    return results


def enrich_articles_with_pubmed_metadata(articles) -> int:
    """Fill missing ``date`` / ``journal`` / ``doi`` / ``authors`` on articles in-place.

    Skipped automatically during unit tests (when ``PYTEST_CURRENT_TEST`` is set)
    so offline tests never make live NCBI calls.
    """
    if os.getenv("PYTEST_CURRENT_TEST") or os.getenv("NETMEDEX_DISABLE_PUBMED_METADATA") == "1":
        return 0
    missing = [a for a in articles if not getattr(a, "date", None)]
    if not missing:
        return 0

    meta_map = fetch_pubmed_metadata([str(a.pmid) for a in missing])
    enriched = 0
    for article in missing:
        info = meta_map.get(str(article.pmid))
        if not info:
            continue
        if not article.date and info.get("date"):
            article.date = info["date"]
            enriched += 1
        if not article.journal and info.get("journal"):
            article.journal = info["journal"]
        if not article.doi and info.get("doi"):
            article.doi = info["doi"]
        if not article.volume and info.get("volume"):
            article.volume = info["volume"]
        if not article.issue and info.get("issue"):
            article.issue = info["issue"]
        if not article.pages and info.get("pages"):
            article.pages = info["pages"]
        if info.get("authors") or info.get("study_category"):
            if article.metadata is None:
                article.metadata = {}
            if info.get("authors") and not article.metadata.get("authors"):
                article.metadata["authors"] = info["authors"]
            if info.get("pubtypes") and not article.metadata.get("pubtypes"):
                article.metadata["pubtypes"] = info["pubtypes"]
            if info.get("study_category") and not article.metadata.get("study_category"):
                article.metadata["study_category"] = info["study_category"]
                article.metadata["is_review"] = bool(info.get("is_review", False))
    return enriched
