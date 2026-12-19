"""Endpoint-only hypothesis generation with one or two unobserved steps."""

from collections import Counter, defaultdict
from itertools import pairwise, permutations
from math import log1p, sqrt
from statistics import mean

from netmedex.mechanism_evidence import direction


class HistoricalGraph:
    def __init__(self, row, features, events):
        self.names = {n: x[0] for n, x in row["entities"].items()}
        self.docs = {n: set(x[1]) for n, x in row["entities"].items()}
        self.by_name = defaultdict(set)
        articles = defaultdict(set)
        self.neighbors = {n: set() for n in self.names}
        self.events = defaultdict(list)
        self.context = Counter()
        self.pairs = Counter()
        for n, ids in self.docs.items():
            self.by_name[self.names[n]].update(ids)
            for pid in ids:
                articles[pid].add(n)
        for pid, nodes in sorted(articles.items()):
            if row["status"].get(pid) != "base":
                raise ValueError("Evidence outside frozen graph")
            for n in nodes:
                self.neighbors[n].update(nodes - {n})
            titles, signal, pairs, _ = features[pid]
            self.context.update(titles + titles + signal)
            self.pairs.update(map(tuple, pairs))
            for a, b, sign, offset, text in events.get(pid, []):
                if {a, b} <= nodes:
                    self.events[a, b].append(
                        {"pmid": pid, "sign": sign, "offset": offset, "quote": text}
                    )
        self.weight = {n: 1 / max(1, len(adj)) for n, adj in self.neighbors.items()}
        self.norm = {
            n: sqrt(sum(self.weight[w] for w in sorted(adj))) for n, adj in self.neighbors.items()
        }
        self.cache = {}

    def endpoint(self, acc):
        return max(
            (n for n, a in self.names.items() if a == acc),
            key=lambda n: (len(self.neighbors[n]), n),
            default=None,
        )

    def event_list(self, a, b):
        return [
            {**e, "direction": label}
            for label, pair in [("forward", (a, b)), ("reverse", (b, a))]
            for e in self.events.get(pair, ())
        ]

    def bridge(self, a, b, path):
        # A different ID with the same accession can make a presumed gap ambiguous.
        if not self.by_name[self.names[a]].isdisjoint(self.by_name[self.names[b]]):
            return None
        if (a, b) not in self.cache:
            shared = self.neighbors[a] & self.neighbors[b]
            self.cache[a, b] = sorted(shared, key=lambda n: (-self.weight[n], n))
        used = {self.names[n] for n in path}
        witnesses = []
        for n in self.cache[a, b]:
            if self.names[n] not in used:
                used.add(self.names[n])
                witnesses.append(n)
                if len(witnesses) == 8:
                    break
        if len(witnesses) < 2:
            return None
        return sum(self.weight[n] for n in witnesses) / (self.norm[a] * self.norm[b]), witnesses

    def describe(self, path):
        result = []
        for a, b in pairwise(path):
            ids = sorted(self.docs[a] & self.docs[b])
            events = self.event_list(a, b)
            step = {
                "pmids": ids,
                "events": events,
                "state": direction(events),
                "hypothetical": not ids,
            }
            if not ids:
                step["state"] = "hypothesis"
                bridge = self.bridge(a, b, path)
                step["witnesses"] = [
                    {
                        "node": self.names[w],
                        "id": w,
                        "left": min(self.docs[a] & self.docs[w]),
                        "right": min(self.docs[b] & self.docs[w]),
                    }
                    for w in (bridge[1] if bridge else [])[:4]
                ]
            result.append(step)
        return {"ids": list(path), "chain": [self.names[n] for n in path], "steps": result}

    def predict(self, start, end, width=36, limit=10):
        s, t = self.endpoint(start), self.endpoint(end)
        if s is None or t is None:
            return [], {}

        def strength(a, n):
            count = len(self.docs[a] & self.docs[n])
            return (
                log1p(count)
                + self.context[n] / (len(self.docs[n]) + 3)
                + 0.4 * count / len(self.docs[n])
            )

        def side(a):
            options = [
                n
                for n in self.neighbors[a]
                if n.endswith(("_Gene", "_Protein")) and self.names[n] not in (start, end)
            ]
            return sorted(options, key=lambda n: (-strength(a, n), n))[:width]

        pool = sorted(set(side(s) + side(t)))
        # Extend with historical pairs explicitly written in the same phrase.
        axes = defaultdict(list)
        for (a, b), _count in sorted(self.pairs.items(), key=lambda item: (-item[1], item[0])):
            if a in self.names and b in self.names and len(axes[a]) < 3:
                axes[a].append(b)
        mids = {(n,) for n in pool} | set(permutations(pool, 2))
        for a in pool:
            for b in axes[a]:
                mids.add((a, b))
                for c in axes[b]:
                    mids.add((a, b, c))
                    for d in axes[c]:
                        mids.add((a, b, c, d))
        ranked = []
        counts = Counter()
        for mid in sorted(mids):
            path = (s, *mid, t)
            chain = tuple(self.names[n] for n in path)
            if len(set(chain)) != len(path):
                continue
            gaps = tuple((u, v) for u, v in pairwise(path) if v not in self.neighbors[u])
            if len(gaps) not in (1, 2) or len(gaps) >= len(path) - 1:
                continue
            bridges = [self.bridge(u, v, path) for u, v in gaps]
            if not all(bridges):
                continue
            counts[len(gaps)] += 1
            known = [(u, v) for u, v in pairwise(path) if (u, v) not in gaps]
            evidence = mean(log1p(len(self.docs[u] & self.docs[v])) for u, v in known)
            context = mean(self.context[n] / (len(self.docs[n]) + 3) for n in mid)
            axis = sum(log1p(self.pairs[u, v]) for u, v in pairwise(mid)) / len(mid)
            forward = sum(direction(self.event_list(u, v)) in ("+", "-") for u, v in known)
            proximity = min(b[0] for b in bridges)
            score = (
                log1p(1000 * proximity) + 0.55 * evidence + context + 0.6 * axis + 0.35 * forward
            )
            ranked.append(
                (-score, path, chain, tuple((self.names[a], self.names[b]) for a, b in gaps))
            )
        # Separate length and gap budgets so short paths cannot fill all slots.
        output = []
        covered = set()
        used = set()
        for size, ngaps in [
            (3, 1),
            (4, 1),
            (3, 1),
            (4, 1),
            (4, 2),
            (3, 1),
            (4, 1),
            (5, 2),
            (6, 2),
            (3, 1),
        ][:limit]:
            options = [r for r in ranked if r[3] not in used]
            if not options:
                break
            choices = [r for r in options if len(r[1]) == size and len(r[3]) == ngaps]
            neg, path, chain, gaps = min(
                choices or options,
                key=lambda r: (r[0] + 0.75 * len(covered.intersection(r[2][1:-1])), r[1]),
            )
            output.append({**self.describe(path), "score": round(-neg, 5)})
            used.add(gaps)
            covered.update(chain[1:-1])
        return output, dict(counts)


def interleave(observed, hypotheses):
    """Replace up to two redundant paths, preserving at least eight original slots."""
    result = list(observed)
    proposals = [p for p in hypotheses if p["chain"] not in [x["chain"] for x in observed]][:2]
    while len(result) + len(proposals) > 10:
        freq = Counter(n for p in result for n in set(p["chain"][1:-1]))

        def priority(i, freq=freq):
            steps = result[i]["steps"]
            novel = sum(freq[n] == 1 for n in result[i]["chain"][1:-1])
            return (any(s["state"] in ("+", "-") for s in steps), novel, -i)

        del result[min(range(len(result)), key=priority)]
    return result + proposals
