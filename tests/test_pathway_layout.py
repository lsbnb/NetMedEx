"""Find Paths A -> B layout (webapp/assets/pathway_layout.js), run under Node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "webapp" / "assets" / "pathway_layout.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# Two paths A -> X -> Y -> B and A -> Z -> B, a direct A -> B edge, and a hop that skips a column.
CASE = {
    "nodes": ["A", "X", "Y", "Z", "B", "W"],
    "edges": [["A", "X"], ["X", "Y"], ["Y", "B"], ["A", "Z"], ["Z", "B"], ["A", "B"], ["A", "W"], ["W", "Y"], ["X", "Z"]],
    "paths": [["A", "X", "Y", "B"], ["A", "Z", "B"], ["A", "W", "Y", "B"]],
    "degree": {},
}


def run(case: dict) -> dict:
    script = f"""
const {{ netmedexPathwayLrLayout }} = require({json.dumps(str(JS))});
const c = {json.dumps(case)};
const t0 = Date.now();
const r = netmedexPathwayLrLayout(c);
const r2 = netmedexPathwayLrLayout(c);
console.log(JSON.stringify({{
  pos: Object.fromEntries(r.positions), bends: Object.fromEntries(r.bends),
  same: JSON.stringify([...r.positions]) === JSON.stringify([...r2.positions]), ms: Date.now() - t0,
}}));
"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout)


def _through(pos, bends, edges, radius=22.0):
    """Edges (as drawn, with bends) passing within `radius` of a node other than their ends."""
    def dist(p, a, b):
        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
        L = dx * dx + dy * dy
        t = 0 if not L else max(0.0, min(1.0, ((p["x"] - a["x"]) * dx + (p["y"] - a["y"]) * dy) / L))
        return ((p["x"] - a["x"] - t * dx) ** 2 + (p["y"] - a["y"] - t * dy) ** 2) ** 0.5

    hits = []
    for u, v in edges:
        mid = bends.get(f"{u}\t{v}") or list(reversed(bends.get(f"{v}\t{u}") or []))
        pts = [pos[u], *mid, pos[v]]
        for n, p in pos.items():
            if n not in (u, v) and any(dist(p, pts[i], pts[i + 1]) < radius for i in range(len(pts) - 1)):
                hits.append((u, v, n))
    return hits


def test_columns_bends_and_no_edge_through_a_node():
    r = run(CASE)
    pos, bends = r["pos"], r["bends"]
    xs = {n: p["x"] for n, p in pos.items()}
    assert xs["A"] == min(xs.values()) and xs["B"] == max(xs.values())
    assert xs["X"] < xs["Y"] < xs["B"]
    # the direct A -> B edge spans every column, so it is routed through dummy points
    assert len(bends.get("A\tB") or bends.get("B\tA")) >= 2
    assert _through(pos, bends, CASE["edges"]) == []
    assert r["same"]  # same graph -> same drawing


def test_large_graph_stays_within_the_time_budget():
    nodes = [f"n{i}" for i in range(60)]
    paths = [["n0", f"n{1 + (i * 7) % 58}", f"n{1 + (i * 13) % 58}", f"n{1 + (i * 29) % 58}", "n59"] for i in range(30)]
    paths = [list(dict.fromkeys(p)) for p in paths]
    edges = sorted({tuple(sorted((p[i], p[i + 1]))) for p in paths for i in range(len(p) - 1)})
    edges += [(f"n{i}", f"n{(i * 5 + 3) % 60}") for i in range(1, 59)]
    r = run({"nodes": nodes, "edges": [list(e) for e in edges], "paths": paths, "degree": {}})
    assert len(r["pos"]) == 60
    assert r["ms"] < 3000  # two runs; the ordering search stops at 300 ms each


def test_mutual_endpoints_and_intermediate_cycle_keep_distinct_columns():
    mutual = {
        "nodes": ["A", "X", "Y", "B"],
        "edges": [["A", "X"], ["X", "B"], ["B", "Y"], ["Y", "A"]],
        "paths": [["A", "X", "B"], ["B", "Y", "A"]],
        "degree": {},
    }
    r_m = run(mutual)
    xs_m = {n: p["x"] for n, p in r_m["pos"].items()}
    assert xs_m["A"] < xs_m["B"]
    assert xs_m["A"] < xs_m["X"] < xs_m["B"]
    assert xs_m["A"] < xs_m["Y"] < xs_m["B"]

    cyclic = {
        "nodes": ["A", "X", "Y", "Z", "B"],
        "edges": [["A", "X"], ["X", "Y"], ["Y", "Z"], ["Z", "X"], ["Z", "B"]],
        "paths": [["A", "X", "Y", "Z", "B"], ["A", "Z", "X", "Y", "B"]],
        "degree": {},
    }
    r_c = run(cyclic)
    xs_c = {n: p["x"] for n, p in r_c["pos"].items()}
    assert xs_c["A"] == min(xs_c.values()) and xs_c["B"] == max(xs_c.values())
    assert len({xs_c["X"], xs_c["Y"], xs_c["Z"]}) >= 2


def test_parallel_same_layer_arcs_stagger_bends():
    mids = ["M1", "M2", "M3", "M4"]
    mid_edges = [[mids[i], mids[j]] for i in range(len(mids)) for j in range(i + 1, len(mids))]
    case = {
        "nodes": ["A", *mids, "B"],
        "edges": [
            *[e for m in mids for e in (["A", m], [m, "B"])],
            *mid_edges,
        ],
        "paths": [["A", m, "B"] for m in mids],
        "degree": {},
    }
    r = run(case)
    bends = r["bends"]
    same_col_bends = [
        pts[0]["x"]
        for k, pts in bends.items()
        if all(part in mids for part in k.split("\t")) and pts
    ]
    assert len(same_col_bends) == 3
    assert len({round(x, 2) for x in same_col_bends}) == 3
