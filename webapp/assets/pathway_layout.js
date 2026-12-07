// Find Paths "A -> B" layout (pathway_lr): Sugiyama layered drawing with crossing reduction.
//
//   1. Layers: path starts in column 0, path ends in the last column, intermediate nodes by
//      hop index pushed right along path steps (as before).
//   2. Long edges: an edge spanning k > 1 columns gets k - 1 dummy points, so it takes part in
//      ordering and is drawn as a polyline through them instead of cutting across columns.
//   3. Ordering: alternating weighted-barycenter sweeps + adjacent-swap transposition, with
//      crossings counted exactly between neighbouring columns (path edges weigh more); the best
//      order of all sweeps and of three starting orders is kept.
//   4. Coordinates: each column's y values follow their neighbours' as closely as the order and
//      the minimum gaps allow (isotonic regression, pool-adjacent-violators); edges between two
//      nodes of the same column are bent sideways so they do not run through the nodes between.
//
// Pure function (no Cytoscape / DOM): input {nodes, edges, paths, degree}, output
// {positions: Map id -> {x, y}, bends: Map "u\tv" -> [{x, y}, ...] interior points from u to v}.
// clientside_scripts_v10.js applies the result; tests run it under Node.

function netmedexPathwayLrLayout(input) {
  const PATH_W = 3;
  const OTHER_W = 1;
  const SAME_W = 4;
  const nodes = (input.nodes || []).map(String);
  const nodeSet = new Set(nodes);
  const degree = input.degree || {};
  const paths = (input.paths || []).map((p) => (p || []).map(String)).filter((p) => p.length >= 2);
  const positions = new Map();
  const bends = new Map();
  if (nodes.length === 0) return { positions, bends, crossings: 0 };
  if (nodes.length === 1) {
    positions.set(nodes[0], { x: 0, y: 0 });
    return { positions, bends, crossings: 0 };
  }

  // ---- 1. layers ---------------------------------------------------------------------------------
  const startIds = new Set();
  const endIds = new Set();
  const startCount = new Map();
  const endCount = new Map();
  const minHop = new Map();
  const ratio = new Map();
  const stepW = new Map(); // "u\tv" -> number of paths stepping u -> v
  const firstSeen = new Map();
  let seen = 0;
  for (const p of paths) {
    const L = p.length - 1;
    if (nodeSet.has(p[0])) {
      startIds.add(p[0]);
      startCount.set(p[0], (startCount.get(p[0]) || 0) + 1);
    }
    if (nodeSet.has(p[L])) {
      endIds.add(p[L]);
      endCount.set(p[L], (endCount.get(p[L]) || 0) + 1);
    }
    p.forEach((u, i) => {
      if (!nodeSet.has(u)) return;
      if (!firstSeen.has(u)) firstSeen.set(u, seen++);
      if (i > 0 && i < L) {
        if (!minHop.has(u) || i < minHop.get(u)) minHop.set(u, i);
        if (!ratio.has(u)) ratio.set(u, []);
        ratio.get(u).push(i / L);
      }
      if (i < L && nodeSet.has(p[i + 1]) && p[i + 1] !== u) {
        const k = `${u}\t${p[i + 1]}`;
        stepW.set(k, (stepW.get(k) || 0) + 1);
      }
    });
  }
  nodes.forEach((n) => { if (!firstSeen.has(n)) firstSeen.set(n, seen++); });
  // Disambiguate mutual start/end endpoints (e.g. A->B and B->A) before fallback so
  // startIds and endIds stay disjoint and non-empty whenever >=2 nodes exist.
  const bothEnds = Array.from(startIds).filter((n) => endIds.has(n));
  bothEnds.sort((a, b) => (firstSeen.get(a) || 0) - (firstSeen.get(b) || 0));
  for (const n of bothEnds) {
    const sc = startCount.get(n) || 0;
    const ec = endCount.get(n) || 0;
    if (ec > sc && startIds.size > 1) {
      startIds.delete(n);
    } else if (sc === ec && endIds.size > 1) {
      // Keep the earlier-seen node as Start and let later mutual endpoint anchor End.
      endIds.delete(n);
    } else if (startIds.size > 1) {
      startIds.delete(n);
    } else {
      endIds.delete(n);
    }
  }
  if (startIds.size === 0) startIds.add(nodes[0]);
  if (endIds.size === 0) {
    for (let i = nodes.length - 1; i >= 0; i--) {
      if (!startIds.has(nodes[i])) {
        endIds.add(nodes[i]);
        break;
      }
    }
    if (endIds.size === 0 && nodes.length >= 2) {
      const last = nodes[nodes.length - 1];
      startIds.delete(last);
      endIds.add(last);
    }
  }
  const meanRatio = (n) => {
    if (startIds.has(n)) return 0;
    if (endIds.has(n)) return 1;
    const s = ratio.get(n);
    return s && s.length ? s.reduce((a, b) => a + b, 0) / s.length : 0.5;
  };
  // Directed steps between intermediate nodes; a 2-cycle keeps its heavier (or earlier) direction.
  const interSteps = [];
  const doneUndir = new Set();
  stepW.forEach((w, k) => {
    const [u, v] = k.split("\t");
    if (startIds.has(u) || endIds.has(u) || startIds.has(v) || endIds.has(v)) return;
    const uk = u < v ? `${u}\t${v}` : `${v}\t${u}`;
    if (doneUndir.has(uk)) return;
    doneUndir.add(uk);
    const back = stepW.get(`${v}\t${u}`) || 0;
    if (w > back || (w === back && (meanRatio(u) < meanRatio(v) || (meanRatio(u) === meanRatio(v) && u < v)))) {
      interSteps.push([u, v]);
    } else {
      interSteps.push([v, u]);
    }
  });
  // Break directed 3+-node cycles among intermediate steps via DFS back-edge removal
  // so longest-path ranking converges without collapsing cyclic nodes into rank 8.
  const interAdj = new Map();
  for (const [u, v] of interSteps) {
    if (!interAdj.has(u)) interAdj.set(u, []);
    interAdj.get(u).push(v);
  }
  const interNodes = Array.from(new Set(interSteps.flat())).sort(
    (a, b) => (meanRatio(a) - meanRatio(b)) || ((firstSeen.get(a) || 0) - (firstSeen.get(b) || 0)) || (a < b ? -1 : 1)
  );
  const dfsState = new Map(); // 0/undefined = unvisited, 1 = visiting, 2 = done
  const dagSteps = [];
  const visitDfs = (u) => {
    dfsState.set(u, 1);
    for (const v of (interAdj.get(u) || [])) {
      const st = dfsState.get(v) || 0;
      if (st === 1) continue; // drop cycle-closing back-edge
      dagSteps.push([u, v]);
      if (st === 0) visitDfs(v);
    }
    dfsState.set(u, 2);
  };
  for (const u of interNodes) {
    if ((dfsState.get(u) || 0) === 0) visitDfs(u);
  }
  // If any intermediate node was not on a path (e.g. manual pathway_lr on non-path selection),
  // spread nodes via undirected BFS distance from startIds instead of dumping all into rank 1.
  if (paths.length === 0 || nodes.some((n) => !startIds.has(n) && !endIds.has(n) && !minHop.has(n))) {
    const bfsAdj = new Map();
    nodes.forEach((n) => bfsAdj.set(n, []));
    for (const e of input.edges || []) {
      const eu = String(e[0]);
      const ev = String(e[1]);
      if (eu !== ev && bfsAdj.has(eu) && bfsAdj.has(ev)) {
        bfsAdj.get(eu).push(ev);
        bfsAdj.get(ev).push(eu);
      }
    }
    const q = [];
    const dist = new Map();
    startIds.forEach((s) => { dist.set(s, 0); q.push(s); });
    for (let qi = 0; qi < q.length; qi++) {
      const u = q[qi];
      const du = dist.get(u);
      for (const v of (bfsAdj.get(u) || [])) {
        if (!dist.has(v)) {
          dist.set(v, du + 1);
          q.push(v);
        }
      }
    }
    nodes.forEach((n) => {
      if (!startIds.has(n) && !endIds.has(n) && !minHop.has(n) && dist.has(n)) {
        minHop.set(n, Math.max(1, Math.min(8, dist.get(n))));
      }
    });
  }
  const rank = new Map();
  nodes.forEach((n) => {
    if (startIds.has(n)) rank.set(n, 0);
    else if (!endIds.has(n)) rank.set(n, Math.max(1, minHop.get(n) || 1));
  });
  const maxRankCap = Math.max(8, nodes.length);
  for (let pass = 0; pass < Math.min(nodes.length, 16); pass++) {
    let changed = false;
    for (const [u, v] of dagSteps) {
      const ru = rank.get(u);
      if (rank.get(v) <= ru && ru + 1 <= maxRankCap) {
        rank.set(v, ru + 1);
        changed = true;
      }
    }
    if (!changed) break;
  }
  let maxRank = 0;
  rank.forEach((r) => { if (r > maxRank) maxRank = r; });
  endIds.forEach((n) => rank.set(n, maxRank + 1));
  const usedRanks = Array.from(new Set(rank.values())).sort((a, b) => a - b);
  const rankToLayer = new Map(usedRanks.map((r, i) => [r, i]));
  const layerOf = new Map(nodes.map((n) => [n, rankToLayer.get(rank.get(n))]));
  const numLayers = usedRanks.length;

  // ---- 2. edges, dummies -------------------------------------------------------------------------
  const pathPairs = new Set();
  stepW.forEach((_w, k) => {
    const [u, v] = k.split("\t");
    pathPairs.add(u < v ? `${u}\t${v}` : `${v}\t${u}`);
  });
  const pairW = new Map();
  for (const e of input.edges || []) {
    const u = String(e[0]);
    const v = String(e[1]);
    if (u === v || !nodeSet.has(u) || !nodeSet.has(v)) continue;
    const k = u < v ? `${u}\t${v}` : `${v}\t${u}`;
    pairW.set(k, pathPairs.has(k) ? PATH_W : OTHER_W);
  }
  pathPairs.forEach((k) => { if (!pairW.has(k)) pairW.set(k, PATH_W); });

  const layers = Array.from({ length: numLayers }, () => []);
  nodes.forEach((n) => layers[layerOf.get(n)].push(n));
  const isDummy = new Set();
  const segs = []; // {a, b, w} with layer(b) = layer(a) + 1
  const chains = []; // {u, v, ids: [u, d1, ..., v]} for edges with dummies
  const sameLayer = []; // [u, v, w]
  pairW.forEach((w, k) => {
    let [u, v] = k.split("\t");
    if (layerOf.get(u) > layerOf.get(v)) [u, v] = [v, u];
    const lu = layerOf.get(u);
    const lv = layerOf.get(v);
    if (lu === lv) {
      sameLayer.push([u, v, w]);
      return;
    }
    const ids = [u];
    for (let l = lu + 1; l < lv; l++) {
      const d = `\u0000d\t${u}\t${v}\t${l}`;
      isDummy.add(d);
      layers[l].push(d);
      ids.push(d);
    }
    ids.push(v);
    for (let i = 0; i + 1 < ids.length; i++) segs.push({ a: ids[i], b: ids[i + 1], w });
    if (ids.length > 2) chains.push({ u, v, ids });
  });
  const layerIdx = (id) => (isDummy.has(id) ? Number(id.split("\t")[3]) : layerOf.get(id));
  const down = new Map(); // id -> [[nbr in next layer, w]]
  const up = new Map(); // id -> [[nbr in previous layer, w]]
  layers.flat().forEach((id) => { down.set(id, []); up.set(id, []); });
  segs.forEach(({ a, b, w }) => { down.get(a).push([b, w]); up.get(b).push([a, w]); });
  const between = Array.from({ length: Math.max(numLayers - 1, 0) }, () => []);
  segs.forEach((s) => between[layerIdx(s.a)].push(s));

  // ---- 3. ordering -------------------------------------------------------------------------------
  const crossBetween = (l, pos) => {
    const es = between[l];
    let c = 0;
    for (let i = 0; i < es.length; i++) {
      const a1 = pos.get(es[i].a);
      const b1 = pos.get(es[i].b);
      for (let j = i + 1; j < es.length; j++) {
        const da = a1 - pos.get(es[j].a);
        const db = b1 - pos.get(es[j].b);
        if (da * db < 0) c += es[i].w * es[j].w;
      }
    }
    return c;
  };
  const posOf = (order) => {
    const pos = new Map();
    order.forEach((col) => col.forEach((id, i) => pos.set(id, i)));
    return pos;
  };
  // An edge inside one column runs past the real nodes between its ends (or must bend around
  // them): count each such node as a crossing, so ordering pulls linked nodes together.
  const sameByLayer = Array.from({ length: numLayers }, () => []);
  sameLayer.forEach(([u, v, w]) => sameByLayer[layerOf.get(u)].push([u, v, w]));
  const sameCost = (l, pos, col) => {
    let c = 0;
    for (const [u, v, w] of sameByLayer[l]) {
      const lo = Math.min(pos.get(u), pos.get(v));
      const hi = Math.max(pos.get(u), pos.get(v));
      for (let i = lo + 1; i < hi; i++) if (!isDummy.has(col[i])) c += w * SAME_W;
    }
    return c;
  };
  const totalCross = (order) => {
    const pos = posOf(order);
    let c = 0;
    for (let l = 0; l + 1 < numLayers; l++) c += crossBetween(l, pos);
    for (let l = 0; l < numLayers; l++) c += sameCost(l, pos, order[l]);
    return c;
  };
  const barySort = (order, l, nbrMap) => {
    const prev = new Map(order[l].map((id, i) => [id, i]));
    const ref = posOf(order);
    const key = (id) => {
      const nb = nbrMap.get(id) || [];
      let sw = 0;
      let swy = 0;
      nb.forEach(([n, w]) => { sw += w; swy += w * ref.get(n); });
      return sw > 0 ? swy / sw : prev.get(id);
    };
    const keyed = order[l].map((id) => [id, key(id)]);
    keyed.sort((x, y) => (x[1] - y[1]) || (prev.get(x[0]) - prev.get(y[0])));
    order[l] = keyed.map((x) => x[0]);
  };
  // Weighted crossings among the edges of a and b (on both sides) when a sits above b.
  const pairCross = (a, b, pos) => {
    let c = 0;
    for (const side of [up, down]) {
      const na = side.get(a);
      const nb = side.get(b);
      if (!na.length || !nb.length) continue;
      for (const [x, wx] of na) {
        const px = pos.get(x);
        for (const [y2, wy] of nb) if (px > pos.get(y2)) c += wx * wy;
      }
    }
    return c;
  };
  const transpose = (order) => {
    const pos = posOf(order);
    let improved = true;
    let rounds = 0;
    while (improved && rounds++ < 12) {
      improved = false;
      for (let l = 0; l < numLayers; l++) {
        const col = order[l];
        const hasSame = sameByLayer[l].length > 0;
        for (let i = 0; i + 1 < col.length; i++) {
          const a = col[i];
          const b = col[i + 1];
          let delta = pairCross(b, a, pos) - pairCross(a, b, pos);
          if (hasSame) {
            const before = sameCost(l, pos, col);
            col[i] = b; col[i + 1] = a; pos.set(b, i); pos.set(a, i + 1);
            delta += sameCost(l, pos, col) - before;
            col[i] = a; col[i + 1] = b; pos.set(a, i); pos.set(b, i + 1);
          }
          if (delta < 0) {
            col[i] = b; col[i + 1] = a; pos.set(b, i); pos.set(a, i + 1);
            improved = true;
          }
        }
      }
    }
  };
  const dummyKey = (id) => {
    const [, u, v] = id.split("\t");
    return (firstSeen.get(u) + firstSeen.get(v)) / 2;
  };
  const startOrders = [
    (id) => (isDummy.has(id) ? dummyKey(id) : firstSeen.get(id)), // order of the ranked paths
    (id) => (isDummy.has(id) ? 1e6 : -(degree[id] || 0)), // hubs first
    (id) => (isDummy.has(id) ? dummyKey(id) : -firstSeen.get(id)),
  ];
  let best = null;
  let bestCross = Infinity;
  const now = () => (typeof performance !== "undefined" ? performance.now() : Date.now());
  const deadline = now() + (input.timeBudgetMs || 300); // keep the best order found so far
  // Then seeded random starting orders while time is left (same graph -> same drawing).
  let seed = 2166136261;
  nodes.forEach((n) => { for (let i = 0; i < n.length; i++) seed = Math.imul(seed ^ n.charCodeAt(i), 16777619) >>> 0; });
  const rand = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
  for (let k = 0; k < 40; k++) {
    const r = new Map();
    startOrders.push((id) => { if (!r.has(id)) r.set(id, rand()); return r.get(id); });
  }
  for (const keyFn of startOrders) {
    if (best && (now() > deadline || bestCross === 0)) break;
    const order = layers.map((col) => col.slice().sort((a, b) => (keyFn(a) - keyFn(b)) || (a < b ? -1 : 1)));
    let c = totalCross(order);
    if (c < bestCross) { bestCross = c; best = order.map((x) => x.slice()); }
    for (let sweep = 0; sweep < 24 && bestCross > 0 && now() <= deadline; sweep++) {
      if (sweep % 2 === 0) for (let l = 1; l < numLayers; l++) barySort(order, l, up);
      else for (let l = numLayers - 2; l >= 0; l--) barySort(order, l, down);
      transpose(order);
      c = totalCross(order);
      if (c < bestCross) { bestCross = c; best = order.map((x) => x.slice()); }
    }
  }
  const order = best;

  // ---- 4. coordinates ----------------------------------------------------------------------------
  const colSpacing = numLayers <= 3 ? 340 : (numLayers <= 5 ? 280 : 240);
  const gap = (a, b) => {
    const da = isDummy.has(a);
    const db = isDummy.has(b);
    if (da && db) return 36;
    if (da || db) return 78;
    return 130;
  };
  const y = new Map();
  order.forEach((col) => {
    let acc = 0;
    col.forEach((id, i) => { if (i > 0) acc += gap(col[i - 1], id); y.set(id, acc); });
    col.forEach((id) => y.set(id, y.get(id) - acc / 2));
  });
  // Closest y values to `want` that keep the column order and minimum gaps (pool adjacent violators).
  const project = (col, want) => {
    const off = [0];
    for (let i = 1; i < col.length; i++) off.push(off[i - 1] + gap(col[i - 1], col[i]));
    const blocks = [];
    col.forEach((_id, i) => {
      blocks.push({ sum: want[i] - off[i], n: 1 });
      while (blocks.length > 1) {
        const b = blocks[blocks.length - 1];
        const a = blocks[blocks.length - 2];
        if (a.sum / a.n <= b.sum / b.n) break;
        blocks.pop();
        a.sum += b.sum;
        a.n += b.n;
      }
    });
    const out = [];
    blocks.forEach((b) => { for (let k = 0; k < b.n; k++) out.push(b.sum / b.n); });
    return out.map((z, i) => z + off[i]);
  };
  const align = (l, useUp, useDown) => {
    const col = order[l];
    const want = col.map((id) => {
      let sw = 0;
      let swy = 0;
      const add = (nb) => nb.forEach(([n, w]) => {
        const ww = isDummy.has(n) || isDummy.has(id) ? w * 2 : w; // keep long edges straight
        sw += ww;
        swy += ww * y.get(n);
      });
      if (useUp) add(up.get(id));
      if (useDown) add(down.get(id));
      return sw > 0 ? 0.25 * y.get(id) + 0.75 * (swy / sw) : y.get(id);
    });
    project(col, want).forEach((v, i) => y.set(col[i], v));
  };
  for (let pass = 0; pass < 10; pass++) {
    for (let l = 1; l < numLayers; l++) align(l, true, pass > 1);
    for (let l = numLayers - 2; l >= 0; l--) align(l, pass > 1, true);
  }
  const realYs = nodes.map((n) => y.get(n));
  const mid = (Math.min(...realYs) + Math.max(...realYs)) / 2;
  const xOf = (l) => l * colSpacing;
  nodes.forEach((n) => positions.set(n, { x: xOf(layerOf.get(n)), y: y.get(n) - mid }));
  chains.forEach(({ u, v, ids }) => {
    bends.set(`${u}\t${v}`, ids.slice(1, -1).map((d) => ({ x: xOf(layerIdx(d)), y: y.get(d) - mid })));
  });
  // Same-column edges: bend out to the side of the column, staggered per slot so
  // multiple same-layer arcs do not overlap on top of each other.
  const sameLayerSlots = new Map();
  sameLayer.forEach(([u, v]) => {
    const col = order[layerOf.get(u)];
    const iu = col.indexOf(u);
    const iv = col.indexOf(v);
    const lo = Math.min(iu, iv);
    const hi = Math.max(iu, iv);
    const blocked = col.slice(lo + 1, hi).some((id) => !isDummy.has(id));
    if (!blocked) return;
    const pu = positions.get(u);
    const pv = positions.get(v);
    // Bend to the side where the nodes in between have fewer edges to cross.
    const inner = col.slice(lo + 1, hi);
    const leftEdges = inner.reduce((a, id) => a + up.get(id).length, 0);
    const rightEdges = inner.reduce((a, id) => a + down.get(id).length, 0);
    const l = layerOf.get(u);
    const side = l === 0 ? -1 : (l === numLayers - 1 ? 1 : (leftEdges < rightEdges ? -1 : 1));
    const slotKey = `${l}\t${side}`;
    const slot = sameLayerSlots.get(slotKey) || 0;
    sameLayerSlots.set(slotKey, slot + 1);
    const bulge = Math.min(colSpacing * 0.46, 56 + 18 * (hi - lo) + 24 * slot);
    bends.set(`${u}\t${v}`, [{ x: pu.x + side * bulge, y: (pu.y + pv.y) / 2 }]);
  });
  return { positions, bends, crossings: bestCross };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { netmedexPathwayLrLayout };
}
