"""Temporal isolation and conservative, quotation-based mechanism checks."""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from datetime import date
from itertools import pairwise

from netmedex.relation_types import relation_polarity


def date_bound(value):
    """Last possible date given the supplied ISO day, month or year."""
    raw = str(value).strip().replace("/", "-")
    if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", raw):
        raise ValueError("Expected YYYY, YYYY-MM or YYYY-MM-DD")
    parts = list(map(int, raw.split("-")))
    y = parts[0]
    m = parts[1] if len(parts) > 1 else 12
    return date(y, m, parts[2] if len(parts) == 3 else calendar.monthrange(y, m)[1])


def eligible_date(records, cutoff):
    """Check every source, using a precise date to refine a matching year."""
    values = set()
    for record in records:
        for k in ("year", "date", "publication_date"):
            if record.get(k) not in (None, ""):
                raw = str(record[k]).strip().replace("/", "-")
                try:
                    date_bound(raw)
                except ValueError:
                    return False
                values.add(raw)
    if not values:
        return False
    precise = max(values, key=len)
    return all(precise.startswith(v) for v in values) and date_bound(precise) <= cutoff


def snapshot(docs, sides, excluded, cutoff, limit=300):
    if limit < 1:
        raise ValueError("limit must be positive")
    reject = set(map(str, excluded))
    authors = {name.casefold() for name in sides.get("target_authors", [])}
    rows = defaultdict(list)
    for side in ("A", "C"):
        for row in sides["sides"][side]:
            pid = str(row["pmid"])
            rows[pid].append(row)
            if len(authors.intersection(a.casefold() for a in row.get("authors", []))) >= 2:
                reject.add(pid)
    allowed = {}
    for doc in docs:
        pid = str(doc["id"])
        if pid in reject or pid not in rows or not pid.isdecimal():
            continue
        meta = [doc.get("infons", {})] + [p.get("infons", {}) for p in doc["passages"]]
        if (
            pid in allowed
            or not eligible_date(meta, cutoff)
            or not eligible_date(rows[pid], cutoff)
        ):
            reject.add(pid)
        else:
            allowed[pid] = doc
    base, rest = set(), set()
    for side in ("A", "C"):
        ids = list(
            dict.fromkeys(
                str(r["pmid"])
                for r in sides["sides"][side]
                if str(r["pmid"]) in allowed and str(r["pmid"]) not in reject
            )
        )
        base.update(ids[:limit])
        rest.update(ids[limit:])
    return [[allowed[pid] for pid in sorted(group)] for group in (base, rest - base)]


_NEGATIVE = re.compile(
    r"\b(?:no|not|neither|without|failed|might|may|could|hypothesized|whether|possibly)\b", re.I
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|[\r\n]+")


def assertions(docs, mentions):
    """Only adjacent annotated spans separated by an explicit signed verb."""
    found = defaultdict(list)
    for doc in docs:
        for passage in doc["passages"]:
            meta = passage.get("infons", {})
            if meta.get("type") not in {"title", "abstract"}:
                continue
            text = passage.get("text") or ""
            positions = defaultdict(set)
            for node, _, _, ann in mentions(passage):
                for loc in ann.get("locations", []):
                    i = loc["offset"] - passage.get("offset", 0)
                    j = i + loc["length"]
                    if 0 <= i < j <= len(text) and text[i:j] == ann.get("text"):
                        positions[i, j].add(node)
            for (i, j), (k, lend) in pairwise(sorted(positions)):
                if k <= j or len(positions[i, j]) != 1 or len(positions[k, lend]) != 1:
                    continue
                verb = text[j:k].strip().lower()
                if not re.fullmatch(r"[a-z]+s", verb):
                    continue
                sign = relation_polarity(verb)
                if not sign:
                    continue
                boundaries = [0, *(m.end() for m in _SENTENCE.finditer(text)), len(text)]
                sentence = next(
                    (text[a:b].strip() for a, b in pairwise(boundaries) if a <= i and lend <= b),
                    "",
                )
                if not sentence or _NEGATIVE.search(sentence) or "?" in sentence:
                    continue
                u, v = next(iter(positions[i, j])), next(iter(positions[k, lend]))
                found[u, v].append(
                    {
                        "pmid": str(doc["id"]),
                        "verb": verb,
                        "sign": sign,
                        "quote": sentence,
                        "species": meta.get("species"),
                        "tissue": meta.get("tissue"),
                    }
                )
    return found


def validate_step(events, reference):
    """Classify direction, sign and explicit context without rewarding missing data."""
    if not reference or not reference.get("sign"):
        return "unlabelled"
    if reference["sign"] not in ("+", "-") or reference.get("direction", "forward") not in (
        "forward",
        "reverse",
    ):
        raise ValueError("Invalid reference polarity or direction")
    states = set()
    for event in events:
        fields = [k for k in ("species", "tissue") if reference.get(k)]
        if any(event.get(k) and event[k] != reference[k] for k in fields):
            states.add("context_mismatch")
        elif any(not event.get(k) for k in fields):
            states.add("unknown")
        elif (
            event["direction"] != reference.get("direction", "forward")
            or event["sign"] != reference["sign"]
        ):
            states.add("conflict")
        else:
            states.add("supported")
    if {"conflict", "supported"} <= states:
        return "mixed"
    return next(
        (x for x in ("conflict", "supported", "context_mismatch") if x in states), "unknown"
    )


def strict_cutoff(requested, received):
    from datetime import timedelta

    if not isinstance(received, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", received):
        raise ValueError("Submission date required")
    return min(requested, date(2024, 12, 31), date.fromisoformat(received) - timedelta(days=1))


def check_reference(row, ref, llm):
    received = ref.get("received")
    cutoff = date.fromisoformat(row["cutoff"])
    if strict_cutoff(cutoff, received) != cutoff or row.get("received") != received:
        raise ValueError("Submission date mismatch or evidence too late")
    public = date.fromisoformat(ref["published"])
    if not 2025 <= public.year <= 2026 or date.fromisoformat(received) > public:
        raise ValueError("Invalid publication window")
    dates = [public]
    for field in ("entrez", "publication", "epub", "preprint"):
        if ref.get(field):
            stamp = ref[field]
            date_bound(stamp)
            dates.append(date.fromisoformat(stamp + {4: "-01-01", 7: "-01", 10: ""}[len(stamp)]))
    if llm and min(dates) <= date(2026, 6, 30):
        raise ValueError("Publication must be after LLM knowledge cutoff")
