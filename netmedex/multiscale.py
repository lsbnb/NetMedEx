"""Rank observed, ID-continuous pathways without reading reference labels."""

from collections import Counter, defaultdict
from itertools import pairwise
from math import log1p, sqrt
from statistics import mean


def local_candidates(row, articles):
    """Score all retained paths before imposing display quotas."""
    names = {k: v[0] for k, v in row["entities"].items()}
    docs = {k: set(v[1]) for k, v in row["entities"].items()}
    size = 0
    title, signal, pairs = Counter(), Counter(), Counter()
    aliases = defaultdict(Counter)
    for pid, state in row["status"].items():
        if state != "base":
            continue
        size += 1
        t, s, joined, terms = articles[pid]
        title.update(t)
        signal.update(s)
        pairs.update(map(tuple, joined))
        for node, alias in terms:
            aliases[node][alias] += 1
    labels = {n: min(counts, key=lambda a: (-counts[a], a)) for n, counts in aliases.items()}
    original = {tuple(path): i for i, path in enumerate(row["methods"]["rank231"], 1)}
    support = {}
    result = {}
    for path in row["retained"] + row["methods"]["extended"]:
        path = tuple(path)
        if len(path) < 3 or path in result or len(set(path)) != len(path):
            continue
        mids = path[1:-1]
        edges = list(pairwise(path))
        for a, b in edges:
            if (a, b) not in support:
                support[a, b] = len(docs[a] & docs[b])
        counts = [support[e] for e in edges]
        if not min(counts):
            raise ValueError("Non-contiguous evidence in observed candidate")
        molecular = sum(n.endswith(("_Gene", "_Protein")) for n in mids) / len(mids)
        context = mean((2 * title[n] + signal[n]) / (len(docs[n]) + 3) for n in mids)
        specificity = mean(1 - log1p(len(docs[n])) / log1p(size) for n in mids)
        # Favour molecular axes explicitly written in this order. A slash is
        # only a lexical clue and does not prove regulation or polarity.
        joint = [pairs[a, b] for a, b in pairwise(mids)]
        axis = (
            mean(
                log1p(x) + 2 * x / (support[a, b] + 2)
                for x, (a, b) in zip(joint, pairwise(mids), strict=True)
            )
            if joint
            else 0
        )
        strength = 0.55 * log1p(min(counts)) + 0.25 * mean(map(log1p, counts))
        balance = mean(sqrt(counts[i] / len(docs[mids[i]])) for i in (0, -1))
        old = original.get(path)
        score = strength + balance + context + specificity + 1.25 * molecular + axis
        result[path] = {
            "score": score,
            "chain": tuple(names[n] for n in path),
            "aliases": tuple(labels.get(n, "") for n in mids),
            "support": counts,
            "axis": joint,
            "context": round(context, 4),
            "specificity": round(specificity, 4),
            "original": old,
        }
    return result


def recover(scales, limit=10):
    """Pool exact ID paths; use cross-scale agreement only as a stability cue."""
    if not 1 <= limit <= 10:
        raise ValueError("Expected a budget in 1..10")
    occurrences = defaultdict(list)
    for budget, paths in sorted(scales.items()):
        ranks = Counter()
        for path in sorted(paths, key=lambda p: (-paths[p]["score"], p)):
            entry = paths[path]
            ranks[len(path)] += 1
            occurrences[path, entry["chain"]].append((budget, ranks[len(path)], entry))
    pool = {}
    for key, items in occurrences.items():
        # These samples are nested, so the same PMID must never count twice.
        best = max(items, key=lambda r: (r[2]["score"], r[0]))
        votes = sum(1 / (1 + (rank - 1) / 10) for _, rank, _ in items) / len(scales)
        previous = max(
            (1 / sqrt(entry["original"]) for _, _, entry in items if entry["original"]), default=0
        )
        score = best[2]["score"] + 1.5 * votes + 0.6 * previous
        pool[key] = {
            **best[2],
            "ids": key[0],
            "score": round(score, 6),
            "source": best[0],
            "ranks": {str(n): rank for n, rank, _ in items},
            "agreement": round(votes, 4),
        }
    chosen = []
    covered = set()
    used = set()
    used_aliases = set()

    def quality(key):
        entry = pool[key]
        mids = key[1][1:-1]
        repeats = sum(n in covered for n in mids)
        alias_repeats = sum(bool(alias) and alias in used_aliases for alias in entry["aliases"])
        return entry["score"] - 1.15 * repeats - 0.25 * max(0, alias_repeats - repeats)

    # Reserve slots for molecular bridges and longer paths separately.
    for depth in (3, 4, 3, 4, 3, 4, 3, 5, 3, 4)[:limit]:
        options = [k for k in pool if k[1] not in used]
        if not options:
            break
        subset = [k for k in options if len(k[0]) == depth]
        winner = min(subset or options, key=lambda k: (-quality(k), k))
        entry = pool[winner]
        chosen.append(entry)
        covered.update(winner[1][1:-1])
        used.add(winner[1])
        used_aliases.update(entry["aliases"])
    return chosen
