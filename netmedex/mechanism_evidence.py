"""Conservative signed wording between two adjacent normalized mentions."""

import re
from collections import defaultdict
from itertools import pairwise

from netmedex.predictive import _NEGATIVE, _SENTENCE
from netmedex.relation_types import RELATION_POLARITY

_UNCERTAIN = re.compile(
    r"\b(?:cannot|can['’]t|unable|unclear|whether|suggests?|likely|possibly|lack(?:s|ed)?|fails?|would|should|potentially)\b|n['’]t\b",
    re.I,
)
_ADVERB = r"(?:(?:significantly|strongly|directly|markedly|selectively|potently|dramatically|also|partially) )?"
_ACTIVE = re.compile(
    _ADVERB + r"([a-z-]+)(?: (?:the )?(?:expression|activation|production|levels?) of)?"
)
_PASSIVE = re.compile(r"(?:is|was|were|are) " + _ADVERB + r"([a-z-]+) by")
_PAST = {
    verb[:-2] + "ed"
    if verb.endswith("sses")
    else verb[:-1] + ("d" if verb.endswith("es") else "ed"): sign
    for verb, sign in RELATION_POLARITY.items()
}


def signed_mentions(passage, mentions):
    text = passage.get("text") or ""
    if passage.get("infons", {}).get("type") not in ("title", "abstract"):
        return
    spans = defaultdict(set)
    for node, _, _, ann in mentions(passage):
        for loc in ann.get("locations", []):
            i = loc["offset"] - passage.get("offset", 0)
            j = i + loc["length"]
            if 0 <= i < j <= len(text) and text[i:j] == ann.get("text"):
                spans[i, j].add(node)
    bounds = [0, *(m.end() for m in _SENTENCE.finditer(text)), len(text)]
    for (i, j), (k, end) in pairwise(sorted(spans)):
        if j >= k or len(spans[i, j]) != 1 or len(spans[k, end]) != 1:
            continue
        middle = " ".join(text[j:k].lower().split())
        passive = _PASSIVE.fullmatch(middle)
        match = passive or _ACTIVE.fullmatch(middle)
        if not match:
            continue
        verb = match[1].replace("-", "")
        sign = _PAST.get(verb) if passive else RELATION_POLARITY.get(verb) or _PAST.get(verb)
        if not sign:
            continue
        sentence = next((text[a:b] for a, b in pairwise(bounds) if a <= i and end <= b), "")
        if (
            not sentence
            or "?" in sentence
            or _NEGATIVE.search(sentence)
            or _UNCERTAIN.search(sentence)
        ):
            continue
        a, b = next(iter(spans[i, j])), next(iter(spans[k, end]))
        if a == b:
            continue
        if passive:
            a, b = b, a
        yield [a, b, sign, passage.get("offset", 0) + i, text[i:end]]


def direction(events):
    signs = {e["sign"] for e in events if e["direction"] == "forward"}
    reverse = any(e["direction"] == "reverse" for e in events)
    if len(signs) > 1 or (signs and reverse):
        return "mixed"
    if signs:
        return signs.pop()
    return "reverse" if reverse else "unknown"
