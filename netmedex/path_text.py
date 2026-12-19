"""Extract traceable, cross-paper co-mentions from the current search graph."""

from __future__ import annotations

import re
from functools import lru_cache
from itertools import pairwise

from netmedex.question_focus import is_generic_node

_SPLIT = re.compile(r"(?<=[.!?])\s+|[\r\n]+")
_CUE = re.compile(
    r"\b(?:activat|inhibit|regulat|suppress|induc|promot|mediat|target|phosphorylat|repress)\w*\b",
    re.I,
)
_NEGATIVE = re.compile(r"\b(?:not|no|neither|without|failed to)\b", re.I)


def _norm(text):
    return " " + re.sub(r"[\W_]+", " ", text.casefold()).strip() + " "


def text_bridges(graph, pool, article_id):
    """Require a shared sentence per edge, with different papers on the two ends.

    A cue is a lexical ranking signal only. It never sets direction, polarity or
    quote-grounding status. All caches are local to a single search.
    """
    titles = graph.graph.get("pmid_title") or {}
    abstracts = graph.graph.get("pmid_abstract") or {}
    if not (titles or abstracts):
        return []

    @lru_cache(None)
    def names(n):
        data = graph.nodes[n]
        aliases = data.get("aliases") or ()
        values = [data.get("name"), *([aliases] if isinstance(aliases, str) else aliases)]
        return {
            s
            for v in values
            if isinstance(v, str)
            and len(v) <= 100
            and len((s := _norm(v)).strip()) >= 3
            and not s.strip().isdecimal()
        }

    @lru_cache(None)
    def sentences(key):
        title = titles.get(key) or titles.get(str(key)) or ""
        abstract = abstracts.get(key) or abstracts.get(str(key)) or ""
        return [
            (i == 0, line, _norm(line))
            for i, text in enumerate((title, abstract))
            if isinstance(text, str)
            for line in _SPLIT.split(text)
            if line.strip() and len(line) <= 800
        ]

    @lru_cache(None)
    def mentions(n, key):
        return {
            i: [s for s in names(n) if s in text] for i, (_, _, text) in enumerate(sentences(key))
        }

    @lru_cache(None)
    def evidence(u, v):
        edge = graph.edges[u, v]
        hits = {}
        for key in edge.get("relations") or edge.get("pmids") or ():
            if not key:
                continue
            pmid = article_id(key)
            if not pmid.isdecimal():
                continue
            left, right = mentions(u, key), mentions(v, key)
            for i, (title, line, _) in enumerate(sentences(key)):
                if not left[i] or not right[i] or _NEGATIVE.search(line):
                    continue
                if not any(a not in b and b not in a for a in left[i] for b in right[i]):
                    continue
                quality = 1 + int(title) + int(bool(_CUE.search(line)))
                hits[pmid] = max(hits.get(pmid, (0, "", "")), (quality, line, str(key)))
        return sorted(hits.items(), key=lambda x: (-x[1][0], x[0]))

    ranked = []
    for route in pool:
        if route.hops < 2 or not all(
            graph.nodes[n].get("type") in {"Gene", "Protein", "Chemical", "Pathway"}
            and not is_generic_node(graph.nodes[n], n)
            for n in route.path[1:-1]
        ):
            continue
        links = [evidence(u, v) for u, v in pairwise(route.path)]
        if not all(links):
            continue
        # If the strongest citations coincide, use the better of the two alternatives.
        ends = [(a, b) for a in links[0][:2] for b in links[-1][:2] if a[0] != b[0]]
        if not ends:
            continue
        first, last = max(ends, key=lambda x: x[0][1][0] + x[1][1][0])
        sources = [first, *(e[0] for e in links[1:-1]), last]
        strength = sum(s[1][0] for s in sources) / route.hops
        if strength <= 1:
            continue
        details = [{"pmid": p, "source": k, "sentence": line} for p, (_, line, k) in sources]
        ranked.append((route.rank - 0.65 * strength, route, details))
    return sorted(ranked, key=lambda item: item[0])
