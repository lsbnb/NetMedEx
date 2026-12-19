"""Traceable, conservative wording extraction for the V2.4.3 audit."""

import re
from collections import defaultdict
from itertools import pairwise

from netmedex.mechanism_evidence import _ACTIVE, _PASSIVE, _PAST, _UNCERTAIN
from netmedex.predictive import _NEGATIVE, _SENTENCE
from netmedex.relation_types import RELATION_POLARITY

_NOUN = {
    "activation": "+",
    "induction": "+",
    "stimulation": "+",
    "upregulation": "+",
    "inhibition": "-",
    "suppression": "-",
    "repression": "-",
    "downregulation": "-",
}
_NOMINAL = re.compile(r"\b(" + "|".join(_NOUN) + r") of (?:the expression of )?$")
_PERTURB = re.compile(
    r"\b(?:silencing|knockdown|deletion|deficiency|inhibition|blockade|loss|inhibitors?|antagonists?|siRNA|knockout)(?: of)?(?: the)?\s*$",
    re.I,
)
_EFFECT = re.compile(
    r"^(?:treatment |administration |overexpression |pretreatment )?(?:significantly |markedly |strongly |directly |also |dose-dependently |effectively |notably |substantially )?([a-z-]+)(?: (?:the )?(?:expression|activation|production|transcription|levels?|protein expression|mrna expression|expression levels?) of)?$"
)
_POLARITY = {
    **RELATION_POLARITY,
    **_PAST,
    "reduced": "-",
    "reduces": "-",
    "elevated": "+",
    "elevates": "+",
    "attenuated": "-",
    "attenuates": "-",
    "restored": None,
}


def extract(p, mentions):
    if p.get("infons", {}).get("type") not in ("title", "abstract"):
        return
    text = p.get("text") or ""
    spans = defaultdict(set)
    for node, _, _, a in mentions(p):
        for loc in a.get("locations", []):
            i = loc["offset"] - p.get("offset", 0)
            j = i + loc["length"]
            if 0 <= i < j <= len(text) and text[i:j] == a["text"]:
                spans[i, j].add(node)
    bounds = [0, *(m.end() for m in _SENTENCE.finditer(text)), len(text)]
    for (i, j), (k, end) in pairwise(sorted(spans)):
        if j >= k or len(spans[i, j]) != 1 or len(spans[k, end]) != 1:
            continue
        mid = " ".join(text[j:k].casefold().split())
        if len(mid) > 110:
            continue
        start = i
        reverse = False
        rule = "active"
        nominal = _NOMINAL.search(text[:i].casefold())
        if mid == "by" and nominal:
            sign = _NOUN[nominal[1]]
            start = nominal.start()
            rule = "nominal"
            reverse = True
        else:
            passive = _PASSIVE.fullmatch(mid) or re.fullmatch(
                r"(?:expression|activity|levels?|protein expression|mrna expression) (?:is|are|was|were) (?:significantly |markedly |also )?([a-z-]+) by",
                mid,
            )
            match = passive or _ACTIVE.fullmatch(mid) or _EFFECT.fullmatch(mid)
            if not match:
                continue
            verb = match[1].replace("-", "")
            sign = _POLARITY.get(verb)
            if passive:
                if not verb.endswith("ed"):
                    continue
                rule = "passive"
                reverse = True
            elif _PERTURB.search(text[:i]):
                continue
        if (
            mid.startswith("-")
            or re.search(
                r"\b(?:increase|decrease|reduction|induction|activation|inhibition|suppression|loss|deletion|knockdown|silencing|effect|treatment|blockade|depletion) (?:in|of) (?:[\w-]+ ){0,4}(?:p-)?$",
                text[:start],
                re.I,
            )
            or re.match(
                r"[-‐‑– ](?:induced|mediated|dependent|inhibitor|antagonist|deficien|knockdown|silencing|depletion|knockout|deletion|blockade)",
                text[end:],
                re.I,
            )
        ):
            continue
        if not sign:
            continue
        sentence = next((text[x:y] for x, y in pairwise(bounds) if x <= start and end <= y), "")
        if (
            not sentence
            or "?" in sentence
            or _NEGATIVE.search(sentence)
            or _UNCERTAIN.search(sentence)
            or re.search(
                r"\b(?:could|didn.t|did not|unlikely|absence of|hypothesi[sz]e)\b", sentence, re.I
            )
        ):
            continue
        a, b = next(iter(spans[i, j])), next(iter(spans[k, end]))
        if reverse:
            a, b = b, a
        if a != b:
            yield [a, b, sign, p.get("offset", 0) + start, text[start:end], rule]
