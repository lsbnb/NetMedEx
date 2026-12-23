// Legend "Newly added" mark on the canvas: green dashed ring outside the node (index.css
// .legend-new-swatch draws the same ring).
const NETMEDEX_NEW_NODE_RING = {
  "outline-width": 4,
  "outline-style": "dashed",
  "outline-color": "#059669",
  "outline-opacity": 1,
  "outline-offset": 11,
};

// Purge any stale sessionStorage from previous versions
try {
  sessionStorage.removeItem("current-session-path");
} catch (e) { }

// Edge strength: the weakest `share` (0-1) of the edges among `elements`.
// Semantic edges are ranked by evidence score (netmedex/edge_evidence.py: paper
// support, LLM confidence, agreement, specificity; older elements fall back to
// the global rank or the LLM confidence), co-occurrence edges by their weight
// (frequency or NPMI). Each kind loses the same share; community edges are
// never hidden. Ties are broken by id so the result is stable.
function netmedexWeakestEdges(elements, share) {
  const all = (elements || []).filter(
    (el) => el && el.data && el.data.source && el.data.id && el.data.edge_type !== "community"
  );
  const semanticScore = (d) =>
    typeof d.evidence_score === "number" ? d.evidence_score
      : typeof d.evidence_rank === "number" ? d.evidence_rank
        : typeof d.relation_confidence === "number" ? d.relation_confidence : 0;
  const weakest = (edges, score) => {
    const n = Math.floor(edges.length * (Number(share) || 0) + 1e-9);
    if (n <= 0) return [];
    return edges
      .map((el) => [score(el.data), String(el.data.id)])
      .sort((a, b) => a[0] - b[0] || (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0))
      .slice(0, n)
      .map((x) => x[1]);
  };
  const semantic = all.filter((el) => el.data.edge_type === "semantic");
  const other = all.filter((el) => el.data.edge_type !== "semantic");
  return weakest(semantic, semanticScore).concat(weakest(other, (d) => Number(d.weight) || 0));
}

// Shared graph access for both Cytoscape mounting conventions.
function netmedexChatGraph() {
  const host = document.getElementById("cy");
  return host && (host._cyto || (host._cyreg && host._cyreg.cy));
}
function netmedexFocusCollection(cy, targets, padding, maxZoom) {
  if (!cy || !targets || !targets.length) return;
  const pad = padding || 100;
  const zCap = typeof maxZoom === "number" ? maxZoom : 1.45;
  const bb = targets.boundingBox();
  if (!bb || !Number.isFinite(bb.x1) || !Number.isFinite(bb.y1)) return;
  const w = cy.width();
  const h = cy.height();
  if (!w || !h) return;
  // Pre-compute bounded zoom & centered pan BEFORE animating so Cytoscape never
  // overshoots to 1000%+ zoom on 1-2 nodes (even if another animation interrupts it).
  const effW = Math.max(bb.w, 160);
  const effH = Math.max(bb.h, 160);
  const targetZoom = Math.max(
    0.15,
    Math.min(zCap, (w - 2 * pad) / effW, (h - 2 * pad) / effH)
  );
  const cx = (bb.x1 + bb.x2) / 2;
  const cyCenter = (bb.y1 + bb.y2) / 2;
  const targetPan = {
    x: w / 2 - cx * targetZoom,
    y: h / 2 - cyCenter * targetZoom,
  };
  cy.stop();
  cy.animate({
    zoom: targetZoom,
    pan: targetPan,
    duration: 420,
    easing: "ease-in-out",
  });
}
// Path label with each hop's real direction on the canvas: "→" / "←" for a
// directional relation, "—" for symmetric relations and co-mention edges.
function netmedexChainLabel(cy, ids, names) {
  names = names || [];
  let out = String(names[0] != null ? names[0] : (ids[0] || ""));
  for (let i = 1; i < Math.max(ids.length, names.length); i++) {
    let arrow = " — ";
    if (cy && ids[i - 1] != null && ids[i] != null) {
      const a = String(ids[i - 1]), b = String(ids[i]);
      const e = cy.edges().filter((x) =>
        (x.data("source") === a && x.data("target") === b) || (x.data("source") === b && x.data("target") === a))[0];
      if (e && e.data("is_directional")) arrow = e.data("source") === a ? " → " : " ← ";
    }
    out += arrow + String(names[i] != null ? names[i] : ids[i]);
  }
  return out;
}

// Pan/zoom out only when some of the given nodes are outside the viewport.
function netmedexEnsureVisible(cy, ids) {
  if (!cy || !ids || !ids.length) return;
  const want = new Set(ids.map(String));
  const nodes = cy.nodes().filter((n) => want.has(String(n.id())));
  if (!nodes.length) return;
  const ext = cy.extent();
  const bb = nodes.boundingBox();
  if (bb.x1 >= ext.x1 && bb.x2 <= ext.x2 && bb.y1 >= ext.y1 && bb.y2 <= ext.y2) return;
  netmedexFocusCollection(cy, cy.nodes(":visible"), 60, 1.45);
}
function netmedexClearPathFocus() {
  window._netmedexActivePathJson = null;
  window._netmedexLastPathwayLrSig = null;
  document.querySelectorAll(".entity-focus-btn.active, .chat-path-line.active, .chat-entity-chip.active").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".path-focus-btn").forEach((button) => {
    button.classList.remove("active");
    button.setAttribute("aria-pressed", "false");
  });
  const saved = window._netmedexPreChatFocus;
  window._netmedexPreChatFocus = null;
  if (window.dash_clientside && typeof window.dash_clientside.set_props === "function") {
    if (saved && Array.isArray(saved.paths) && saved.paths.length > 0) {
      window.dash_clientside.set_props("twohop-highlight-paths", { data: saved.paths });
    } else {
      window.dash_clientside.set_props("twohop-highlight-paths", { data: [] });
    }
  }
  // Smoothly restore the previous camera only when a saved pre-chat spotlight existed,
  // so toggling off a path pill leaves the user's topology & viewport undisturbed.
  if (saved && typeof saved.zoom === "number" && saved.pan) {
    setTimeout(function () {
      const cy = netmedexChatGraph();
      if (!cy) return;
      try {
        cy.stop();
        cy.animate({ zoom: Math.min(saved.zoom, 1.45), pan: saved.pan, duration: 380, easing: "ease-in-out" });
      } catch (e) { }
    }, 160);
  }
}
function netmedexIsolateOn() {
  const el = document.getElementById("isolate-subnetwork-toggle");
  const input = el && (el.matches("input") ? el : el.querySelector("input"));
  return !!(input && input.checked);
}
function netmedexBindPathReset() {
  // Keep path focus intact on canvas taps (empty space or node/edge clicks) so
  // inspecting nodes/edges or panning never unexpectedly drops the highlighted
  // pathways and floods the canvas with background links. Users clear path focus
  // explicitly via the Clear button, toggling the active pill, or Reset Graph View.
  return netmedexChatGraph();
}

function netmedexResolveNodeOverlaps(cy, targetNodes, minGap = 18, maxIter = 20) {
  if (!cy) return false;
  const rawNodes = (targetNodes && targetNodes.length ? targetNodes : cy.nodes(":visible"))
    .filter((n) => !n.isParent() && !n.hasClass("cy-expand-collapse-collapsed-node"));
  const nodes = rawNodes.sort((a, b) => String(a.id()).localeCompare(String(b.id())));
  const n = nodes.length;
  if (n < 2 || n > 400) return false;

  const halfGap = minGap * 0.5;
  const boxes = [];
  for (let i = 0; i < n; i++) {
    const node = nodes[i];
    const p = node.position();
    const bb = node.boundingBox({ includeLabels: true, includeOverlays: false });
    const w = Math.min(Math.max((bb && bb.w) || 40, 28), 160);
    const h = Math.min(Math.max((bb && bb.h) || 32, 28), 100);
    boxes.push({
      node,
      x: p.x,
      y: p.y,
      hx: w * 0.5 + halfGap,
      hy: h * 0.5 + halfGap,
    });
  }

  let moved = false;
  for (let iter = 0; iter < maxIter; iter++) {
    const dxArr = new Array(n).fill(0);
    const dyArr = new Array(n).fill(0);
    let maxPen = 0;
    for (let i = 0; i < n; i++) {
      const a = boxes[i];
      for (let j = i + 1; j < n; j++) {
        const b = boxes[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const ox = (a.hx + b.hx) - Math.abs(dx);
        const oy = (a.hy + b.hy) - Math.abs(dy);
        if (ox > 0 && oy > 0) {
          const pen = Math.min(ox, oy);
          if (pen > maxPen) maxPen = pen;
          if (ox <= oy) {
            const sx = dx === 0 ? -1 : Math.sign(dx);
            const push = sx * ox * 0.24;
            dxArr[i] += push;
            dxArr[j] -= push;
          } else {
            const sy = dy === 0 ? -1 : Math.sign(dy);
            const push = sy * oy * 0.24;
            dyArr[i] += push;
            dyArr[j] -= push;
          }
        }
      }
    }
    if (maxPen < 1.0) break;
    moved = true;
    for (let i = 0; i < n; i++) {
      boxes[i].x += dxArr[i];
      boxes[i].y += dyArr[i];
    }
  }

  if (moved) {
    cy.batch(function () {
      for (let i = 0; i < n; i++) {
        boxes[i].node.position({ x: boxes[i].x, y: boxes[i].y });
      }
    });
  }
  return moved;
}

// Keep small disconnected components next to the main network. fCoSE started
// from server positions (randomize: false) expands the largest component but
// leaves the small ones where they were, so they end up in a far corner and the
// viewport fit shrinks the main network. After a whole-graph force layout the
// smaller components are packed in rows just under the largest one.
function netmedexPackComponents(cy) {
  if (!cy || cy.nodes(":parent").length) return false;
  const comps = cy.elements().components()
    .filter(function (c) { return c.nodes().length > 0; })
    .sort(function (a, b) { return b.nodes().length - a.nodes().length; });
  if (comps.length < 2) return false;
  const main = comps[0].boundingBox();
  const gap = 60;
  const rowWidth = Math.max(main.w, 400);
  let x = main.x1, y = main.y2 + gap * 1.5, rowHeight = 0;
  cy.batch(function () {
    for (let i = 1; i < comps.length; i++) {
      const comp = comps[i];
      const bb = comp.boundingBox();
      if (x > main.x1 && x + bb.w > main.x1 + rowWidth) {
        x = main.x1; y += rowHeight + gap; rowHeight = 0;
      }
      const dx = x - bb.x1, dy = y - bb.y1;
      comp.nodes().positions(function (n) {
        return { x: n.position("x") + dx, y: n.position("y") + dy };
      });
      x += bb.w + gap;
      rowHeight = Math.max(rowHeight, bb.h);
    }
  });
  return true;
}
// fCoSE / CoSE draw on Math.random, so the same network and settings came out
// differently each time (switching Full network -> Question focus -> Full
// network moved all 443 nodes). Each layout runs with a fixed seed instead;
// the computation is synchronous, and Math.random is restored as soon as the
// positions are ready.
function netmedexSeededRandom(seed) {
  let a = seed >>> 0;
  return function () {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const NETMEDEX_NATIVE_RANDOM = Math.random;
function netmedexRestoreRandom() {
  Math.random = NETMEDEX_NATIVE_RANDOM;
}
function netmedexBindComponentPacking() {
  const cy = netmedexChatGraph();
  if (!cy || cy._netmedexPackBound) return;
  cy._netmedexPackBound = true;
  if (!cy._netmedexEdgeHoverBound) {
    cy._netmedexEdgeHoverBound = true;
    cy.on("mouseover", "edge", function (evt) {
      try { evt.target.addClass("netmedex-edge-hover"); } catch (e) { }
    });
    cy.on("mouseout", "edge", function (evt) {
      try { evt.target.removeClass("netmedex-edge-hover"); } catch (e) { }
    });
  }
  cy.on("layoutstart", function () {
    Math.random = netmedexSeededRandom(20261112);
    // Safety net in case a layout never reports ready/stop.
    setTimeout(netmedexRestoreRandom, 0);
  });
  cy.on("layoutready layoutstop", netmedexRestoreRandom);
  cy.on("layoutstop", function (evt) {
    const opts = (evt.layout && evt.layout.options) || {};
    if (!["fcose", "cose", "concentric", "breadthfirst"].includes(opts.name)) return;
    // Subnetwork re-layouts handle their own targetNodes overlap check & camera fit.
    if (opts.eles && opts.eles.nodes().length < cy.nodes().length) return;
    try {
      netmedexResolveNodeOverlaps(cy);
      if ((opts.name === "fcose" || opts.name === "cose") && netmedexPackComponents(cy) && opts.fit !== false) {
        cy.fit(undefined, opts.padding || 60);
      }
    } catch (e) { }
  });
}
setInterval(netmedexBindComponentPacking, 500);

window.dash_clientside = window.dash_clientside || {}

function create_pmid_table(pmids, pmid_title, pmid_meta) {
  const pubtator_href = "https://pubmed.ncbi.nlm.nih.gov/"
  const lookupMeta = (pmid) => {
    if (!pmid_meta) return { year: null, citations: null }
    const entry = pmid_meta[pmid] ?? pmid_meta[String(pmid)] ?? pmid_meta[Number(pmid)]
    if (entry && typeof entry === "object") {
      return { year: entry.year || null, citations: entry.citations ?? null }
    }
    if (typeof entry === "number") {
      return { year: null, citations: entry }
    }
    return { year: null, citations: null }
  }
  const hasAnyCitations = (pmids || []).some((p) => {
    const c = lookupMeta(p).citations
    return c !== null && c !== undefined
  })

  const headerCols = [
    { type: "Th", namespace: "dash_html_components", props: { children: "No." } },
    { type: "Th", namespace: "dash_html_components", props: { children: "PMID" } },
    { type: "Th", namespace: "dash_html_components", props: { children: "Year" } },
    { type: "Th", namespace: "dash_html_components", props: { children: "Title" } },
  ]
  if (hasAnyCitations) {
    headerCols.push({ type: "Th", namespace: "dash_html_components", props: { children: "Citations" } })
  }

  const pmid_table = {
    type: "Table",
    namespace: "dash_html_components",
    props: {
      className: "table table-bordered table-striped table-sm",
      children: [
        {
          type: "Thead",
          namespace: "dash_html_components",
          props: {
            children: [
              {
                type: "Tr",
                namespace: "dash_html_components",
                props: { children: headerCols }
              }
            ]
          }
        },
        {
          type: "Tbody",
          namespace: "dash_html_components",
          props: { children: [] }
        }
      ]
    }
  }

  const table_entry = pmid_table.props.children[1].props.children
  const safeTitle = (pmid) => {
    if (!pmid_title) return "—"
    return pmid_title[pmid] || pmid_title[String(pmid)] || pmid_title[Number(pmid)] || "—"
  }

  pmids.forEach((pmid, index) => {
    const title = safeTitle(pmid)
    const meta = lookupMeta(pmid)
    const rowCols = [
      {
        type: "Td",
        namespace: "dash_html_components",
        props: { children: `${index + 1}` }
      },
      {
        type: "Td",
        namespace: "dash_html_components",
        props: {
          children: {
            type: "A",
            namespace: "dash_html_components",
            props: {
              href: pubtator_href + pmid,
              target: "_blank",
              children: pmid,
            }
          }
        }
      },
      {
        type: "Td",
        namespace: "dash_html_components",
        props: {
          children: meta.year ? String(meta.year) : "—",
          style: { whiteSpace: "nowrap" }
        }
      },
      {
        type: "Td",
        namespace: "dash_html_components",
        props: { children: title }
      }
    ]
    if (hasAnyCitations) {
      rowCols.push({
        type: "Td",
        namespace: "dash_html_components",
        props: {
          children: meta.citations !== null && meta.citations !== undefined ? String(meta.citations) : "—",
          style: { textAlign: "right", whiteSpace: "nowrap" }
        }
      })
    }

    table_entry.push({
      type: "Tr",
      namespace: "dash_html_components",
      props: { children: rowCols }
    })
  })

  return pmid_table
}

window.dash_clientside.clientside = {
  info_scroll: function (trigger) {
    const infoElements = document.querySelectorAll("[data-tooltip]")
    const rootElement = document.querySelector(":root")

    infoElements.forEach((infoElement) => {
      infoElement.addEventListener("mouseover", () => {
        const position = infoElement.getBoundingClientRect()
        if (infoElement.classList.contains("info-right")) {
          rootElement.style.setProperty("--tooltip-x", `${position.right}px`)
        } else {
          rootElement.style.setProperty("--tooltip-x", `${position.left}px`)
        }
        rootElement.style.setProperty("--tooltip-y", `${position.bottom}px`)
      })
    })

    return null
  },
  show_edge_info: function (selected_edges, tap_edge, pmid_title, pmid_citations) {
    selected_edges = selected_edges || [];
    function check_if_selected(tap_edge) {
      for (let i = 0; i < selected_edges.length; i++) {
        if (selected_edges[i] && selected_edges[i].id === tap_edge.id) {
          return true
        }
      }
      return false
    }

    function get_z_index(display) {
      return display === "none" ? -100 : 100
    }

    let elements = []
    let display = "none"

    const nodeContainer = document.getElementById("node-info-container")
    if (nodeContainer) {
      nodeContainer.style.display = "none"
      nodeContainer.style.zIndex = -100
    }

    if (tap_edge !== undefined) {
      if (!check_if_selected(tap_edge)) {
        return [{ "display": display, "zIndex": get_z_index(display) }, elements]
      }

      const node_1 = tap_edge.source_name || "Unknown"
      const node_2 = tap_edge.target_name || "Unknown"
      const relation = tap_edge.relation_display || "interacts with"

      // Semantic edges had no label here and showed "undefined 1: ...".
      // A directed relation names its source and target.
      let label1, label2
      if (tap_edge.edge_type === "community") {
        label1 = "Community 1"; label2 = "Community 2"
      } else if (tap_edge.is_directional) {
        label1 = "Source"; label2 = "Target"
      } else {
        label1 = "Node 1"; label2 = "Node 2"
      }
      elements.push({ props: { children: `${label1}: ${node_1}` }, type: "P", namespace: "dash_html_components" })
      elements.push({ props: { children: `${label2}: ${node_2}` }, type: "P", namespace: "dash_html_components" })
      elements.push({ props: { children: `Relation: ${relation}` }, type: "P", namespace: "dash_html_components" })

      // Evidence strength (netmedex/edge_evidence.py): score + rank within this graph
      if (typeof tap_edge.evidence_score === "number") {
        const rank = typeof tap_edge.evidence_rank === "number" ? tap_edge.evidence_rank : null
        const topPct = rank === null ? null : Math.max(1, Math.round((1 - rank) * 100))
        const papers = tap_edge.evidence_support || 0
        elements.push({
          props: {
            children: `Evidence strength: ${tap_edge.evidence_score.toFixed(2)}` +
              (topPct === null ? "" : ` (top ${topPct}% of this graph)`) +
              ` · ${papers} paper${papers === 1 ? "" : "s"} report the primary relation`,
            style: { fontWeight: "bold" }
          },
          type: "P",
          namespace: "dash_html_components"
        })
      }

      // Consensus tier badge (Original Study / High Consensus vs Review-Only)
      if (tap_edge.consensus_tier) {
        const origCnt = Number(tap_edge.original_pmid_count || 0)
        const revCnt = Number(tap_edge.review_pmid_count || 0)
        const tierColors = {
          "High Consensus": { bg: "#dcfce7", fg: "#166534", border: "#86efac" },
          "Original Study": { bg: "#dbeafe", fg: "#1e40af", border: "#93c5fd" },
          "Review-Only": { bg: "#fef3c7", fg: "#92400e", border: "#fcd34d" },
        }
        const pal = tierColors[tap_edge.consensus_tier] || { bg: "#f1f5f9", fg: "#334155", border: "#cbd5e1" }
        const countsText = (origCnt || revCnt)
          ? ` (${origCnt} original, ${revCnt} review)`
          : ""
        elements.push({
          type: "Div",
          namespace: "dash_html_components",
          props: {
            style: { marginTop: "4px", marginBottom: "6px" },
            children: {
              type: "Span",
              namespace: "dash_html_components",
              props: {
                children: `${tap_edge.consensus_tier}${countsText}`,
                style: {
                  display: "inline-block",
                  fontSize: "0.78em",
                  fontWeight: "600",
                  padding: "2px 8px",
                  borderRadius: "999px",
                  backgroundColor: pal.bg,
                  color: pal.fg,
                  border: `1px solid ${pal.border}`,
                }
              }
            }
          }
        })
      }

      // Display semantic relationship information if available
      if (tap_edge.relations && Object.keys(tap_edge.relations).length > 0) {
        elements.push({
          props: {
            children: "Semantic Relationships:",
            style: { fontWeight: "bold", marginTop: "10px" }
          },
          type: "P",
          namespace: "dash_html_components"
        })

        // Iterate through PMIDs and their relations
        Object.entries(tap_edge.relations).forEach(([pmid, relation_types]) => {
          const relationArray = Array.from(relation_types)
          relationArray.forEach(relationType => {
            // Get confidence and evidence for this relation
            const confidence = tap_edge.confidences?.[pmid]?.[relationType] || "N/A"
            const evidence = tap_edge.evidences?.[pmid]?.[relationType] || "No evidence available"

            // Create a card for each relationship
            elements.push({
              type: "Div",
              namespace: "dash_html_components",
              props: {
                style: {
                  backgroundColor: "#f8f9fa",
                  padding: "10px",
                  marginTop: "8px",
                  borderRadius: "4px",
                  borderLeft: "3px solid #007bff"
                },
                children: [
                  {
                    props: {
                      children: `Relation: ${relationType}`,
                      style: { fontWeight: "bold", color: "#007bff" }
                    },
                    type: "P",
                    namespace: "dash_html_components"
                  },
                  {
                    props: {
                      children: `Confidence: ${typeof confidence === 'number' ? confidence.toFixed(2) : confidence}`,
                      style: { fontSize: "0.9em", marginTop: "4px" }
                    },
                    type: "P",
                    namespace: "dash_html_components"
                  },
                  {
                    props: {
                      children: `Evidence: "${evidence}"`,
                      style: {
                        fontSize: "0.85em",
                        fontStyle: "italic",
                        marginTop: "4px",
                        color: "#495057"
                      }
                    },
                    type: "P",
                    namespace: "dash_html_components"
                  },
                  {
                    props: {
                      children: [
                        "PMID: ",
                        {
                          type: "A",
                          namespace: "dash_html_components",
                          props: {
                            href: `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`,
                            target: "_blank",
                            rel: "noopener noreferrer",
                            children: `${pmid}`,
                            style: {
                              color: "#0d6efd",
                              textDecoration: "underline",
                              cursor: "pointer",
                              fontWeight: "500"
                            }
                          }
                        }
                      ],
                      style: { fontSize: "0.85em", marginTop: "4px", color: "#6c757d" }
                    },
                    type: "P",
                    namespace: "dash_html_components"
                  }
                ]
              }
            })
          })
        })
      }

      const edge_table = create_pmid_table(tap_edge.pmids, pmid_title, pmid_citations)
      display = "block"
      elements.push(edge_table)
    }


    return [
      {
        display: display,
        zIndex: get_z_index(display),
      },
      elements,
    ]
  },
  show_node_info: function (selected_nodes, tap_node, pmid_title, pmid_citations) {
    selected_nodes = selected_nodes || [];
    function check_if_selected(tap_node) {
      for (let i = 0; i < selected_nodes.length; i++) {
        if (selected_nodes[i] && selected_nodes[i].id === tap_node.id) {
          return true
        }
      }
      return false
    }

    function get_z_index(display) {
      return display === "none" ? -100 : 100
    }

    let elements = []
    let display = "none"

    const edgeContainer = document.getElementById("edge-info-container")
    if (edgeContainer) {
      edgeContainer.style.display = "none"
      edgeContainer.style.zIndex = -100
    }

    if (tap_node !== undefined) {
      if (!check_if_selected(tap_node)) {
        return [{ "display": display, "zIndex": get_z_index(display) }, elements]
      }

      // Node Name Header
      elements.push({
        type: "P",
        namespace: "dash_html_components",
        props: {
          children: tap_node.label.trim(),
          style: { fontWeight: "bold", fontSize: "1.1em", borderBottom: "1px solid #ddd", paddingBottom: "5px", marginBottom: "8px" }
        }
      })

      // Type Field
      const node_type = tap_node.node_type || "Unknown"
      elements.push({
        type: "P",
        namespace: "dash_html_components",
        props: {
          children: [
            { type: "Span", namespace: "dash_html_components", props: { children: "Type: ", style: { fontWeight: "bold" } } },
            node_type
          ],
          style: { marginBottom: "4px" }
        }
      })

      // Degree Field
      const degree = tap_node.degree !== undefined ? tap_node.degree : 0
      elements.push({
        type: "P",
        namespace: "dash_html_components",
        props: {
          children: [
            { type: "Span", namespace: "dash_html_components", props: { children: "Degree: ", style: { fontWeight: "bold" } } },
            String(degree)
          ],
          style: { marginBottom: "4px" }
        }
      })

      let identifier = tap_node.standardized_id
      let href = null

      const NCBI_TAXONOMY = "https://www.ncbi.nlm.nih.gov/Taxonomy/Browser/wwwtax.cgi?id="
      const NCBI_GENE = "https://www.ncbi.nlm.nih.gov/gene/"
      const NCBI_MESH = "https://meshb.nlm.nih.gov/record/ui?ui="

      if (identifier !== "-" && identifier !== "") {
        if (node_type === "Species") {
          href = NCBI_TAXONOMY + identifier
          identifier = "NCBI Taxonomy: " + identifier
        } else if (node_type === "Gene") {
          href = NCBI_GENE + identifier
          identifier = "NCBI Gene: " + identifier
        } else if (node_type === "Chemical" || node_type === "Disease") {
          if (identifier.startsWith("MESH:")) {
            href = NCBI_MESH + identifier.replace("MESH:", "")
          }
        }
      }

      if (href) {
        elements.push({
          type: "P",
          namespace: "dash_html_components",
          props: {
            children: [
              { type: "Span", namespace: "dash_html_components", props: { children: "ID: ", style: { fontWeight: "bold" } } },
              {
                type: "A",
                namespace: "dash_html_components",
                props: { href: href, target: "_blank", children: identifier }
              }
            ],
            style: { marginBottom: "8px" }
          }
        })
      } else if (identifier && identifier !== "-") {
        elements.push({
          type: "P",
          namespace: "dash_html_components",
          props: {
            children: [
              { type: "Span", namespace: "dash_html_components", props: { children: "ID: ", style: { fontWeight: "bold" } } },
              identifier
            ],
            style: { marginBottom: "8px" }
          }
        })
      }

      const node_table = create_pmid_table(tap_node.pmids, pmid_title, pmid_citations)
      display = "block"
      elements.push(node_table)
    }

    return [
      {
        display: display,
        zIndex: get_z_index(display),
      },
      elements,
    ]
  },
  sync_llm_toggles: function (provider, openai_api_key, google_api_key, google_model, local_url, local_model, openrouter_api_key, openrouter_model, groq_api_key, groq_model) {
    // Check if the user has entered an API key in the browser UI.
    // NOTE: When the API key lives only in the server .env (not in the browser input),
    // all key inputs will be empty strings — in that case we must NOT fall back to
    // co-occurrence, because the Python-side callback (sync_ai_toggle_from_server)
    // will have already set "semantic" based on the live llm_client state.
    // Using window.dash_clientside.no_update preserves the server-side value.
    if (provider === "openai") {
      if (openai_api_key && openai_api_key.trim().startsWith("sk-")) {
        return [true, "semantic"];
      }
    } else if (provider === "google") {
      if (google_api_key && google_api_key.trim() !== "" && google_model && google_model.trim() !== "") {
        return [true, "semantic"];
      }
    } else if (provider === "openrouter") {
      if (openrouter_api_key && openrouter_api_key.trim() !== "" && openrouter_model && openrouter_model.trim() !== "") {
        return [true, "semantic"];
      }
    } else if (provider === "groq") {
      if (groq_api_key && groq_api_key.trim() !== "" && groq_model && groq_model.trim() !== "") {
        return [true, "semantic"];
      }
    } else if (provider === "local") {
      if (local_url && local_url.trim() !== "" && local_model && local_model.trim() !== "") {
        return [true, "semantic"];
      }
    }
    // No key in the browser — do NOT override the server-side toggle state.
    // The Python callback sync_ai_toggle_from_server handles the case where
    // the API key is configured via .env on the server side.
    return window.dash_clientside.no_update;
  },
  apply_graph_visual_filters: function (
    threshold,
    searchQuery,
    visibleNodeTypes,
    elements,
    twohopPaths,
    visibleEdgeTypes,
    edgeLabelToggle,
    bridgeModeToggle,
    isolateSubnetworkToggle,
    timelineMode,
    yearRange,
    recencyColorToggle,
    selectedNodeData,
    changesOnly,
    current_stylesheet,
    expandHistory
  ) {
    // Backward-compatibility support for variable call signatures
    if (arguments.length === 6) {
      current_stylesheet = arguments[5];
      visibleEdgeTypes = ["semantic", "node", "community"];
      edgeLabelToggle = ["show_edge_labels"];
      bridgeModeToggle = true;
      isolateSubnetworkToggle = false;
      timelineMode = "all";
      yearRange = null;
      recencyColorToggle = false;
      selectedNodeData = null;
    } else if (arguments.length === 7) {
      current_stylesheet = arguments[6];
      edgeLabelToggle = ["show_edge_labels"];
      bridgeModeToggle = true;
      isolateSubnetworkToggle = false;
      timelineMode = "all";
      yearRange = null;
      recencyColorToggle = false;
      selectedNodeData = null;
    } else if (arguments.length === 8) {
      current_stylesheet = arguments[7];
      bridgeModeToggle = true;
      isolateSubnetworkToggle = false;
      timelineMode = "all";
      yearRange = null;
      recencyColorToggle = false;
      selectedNodeData = null;
    } else if (arguments.length === 9) {
      current_stylesheet = arguments[8];
      isolateSubnetworkToggle = false;
      timelineMode = "all";
      yearRange = null;
      recencyColorToggle = false;
      selectedNodeData = null;
    } else if (arguments.length === 11) {
      current_stylesheet = arguments[9];
      expandHistory = arguments[10];
      timelineMode = "all";
      yearRange = null;
      recencyColorToggle = false;
      selectedNodeData = null;
    } else if (arguments.length === 13) {
      recencyColorToggle = arguments[10];
      current_stylesheet = arguments[11];
      expandHistory = arguments[12];
      yearRange = null;
      selectedNodeData = null;
    } else if (arguments.length === 15) {
      current_stylesheet = arguments[13];
      expandHistory = arguments[14];
    } else if (arguments.length === 14) {
      current_stylesheet = arguments[12];
      expandHistory = arguments[13];
      selectedNodeData = null;
    }
    const triggeredList = (window.dash_clientside && window.dash_clientside.callback_context && Array.isArray(window.dash_clientside.callback_context.triggered))
      ? window.dash_clientside.callback_context.triggered
      : [];
    const triggeredBySelectionOnly =
      triggeredList.length > 0 &&
      triggeredList.every((t) => t && t.prop_id === "cy.selectedNodeData");
    if (triggeredBySelectionOnly && !Boolean(isolateSubnetworkToggle)) {
      return window.dash_clientside.no_update;
    }
    const enableTriadBridges = bridgeModeToggle !== false;
    const isolateSubnetwork = Boolean(isolateSubnetworkToggle);
    const activeTimelineMode = String(timelineMode || "all");
    const colorByRecency = Boolean(recencyColorToggle);
    const activeRootIds = [];

    const CHUNK_SIZE = 200;
    const isDynamic = (rule) => {
      if (!rule) return false;
      if (rule._netmedex_dynamic === true) return true;
      const selector = rule.selector || "";
      const style = rule.style || {};
      // Signature of our dynamic rules (search highlight, confidence filter, etc.)
      if (selector.includes('[id="') || selector.includes("is_inferred_gap") || selector.includes("[expansion")) return true;
      // Edge label toggling & hover/selection rules
      if (selector === "edge.netmedex-edge-hover, edge:selected") return true;
      if (selector === "edge" && (style.label === "" || style.content === "" || style["text-background-opacity"] === 0)) return true;
      if (selector === "edge" && style.label === "data(relation_display)" && !style.width) return true;
      // Reset rules
      if (selector === "node" && style.opacity === 1 && style["text-opacity"] === 1) return true;
      if (selector === "edge" && style.opacity === 1 && !style.width) return true;
      if (selector === "edge" && style["curve-style"] === "bezier" && style["line-opacity"] === 0.9) return true;
      if (selector === ":parent" && style["z-compound-depth"] === "bottom") return true;
      if (selector === ":parent" && style["background-opacity"] === 0 && style["border-width"] === 0) return true;
      // Include 2-hop path dim opacities (0.015/0.06 for edges, 0.06/0.15 for nodes) and
      // dynamic events rules so they are ALWAYS stripped before the next re-render —
      // otherwise they survive as "base rules" and leave edges unclickable after Clear.
      if (style.opacity === 0.015 || style.opacity === 0.06 || style.opacity === 0.1 ||
        style.opacity === 0.15 || style.opacity === 0.2 || style.opacity === 0.95 ||
        style.opacity === 0.05 || style.events === "no" || style.events === "yes") return true;
      if (style["border-color"] === "#ff6b00") return true;
      // 2-hop path endpoint/bridge node borders
      if (style["border-color"] === "#ffd700" || style["border-color"] === "#2271b3") return true;
      // 2-hop path edge highlight
      if (style["line-color"] === "#ff7700") return true;
      return false;
    };

    const stripDynamicRules = (rules) => (Array.isArray(rules) ? rules : []).filter(
      (rule) => !isDynamic(rule)
    );

    let base_rules = [];
    if (Array.isArray(current_stylesheet) && current_stylesheet.length > 0) {
      base_rules = stripDynamicRules(current_stylesheet);
      window.__netmedex_base_stylesheet = base_rules;
    } else if (Array.isArray(window.__netmedex_base_stylesheet)) {
      base_rules = [...window.__netmedex_base_stylesheet];
    } else {
      return window.dash_clientside.no_update;
    }

    const new_stylesheet = [...base_rules];
    const graphElements = Array.isArray(elements) ? elements : [];
    const nodeElements = [];
    const edgeElements = [];
    for (const el of graphElements) {
      if (!el || !el.data) continue;
      if (el.data.source && el.data.target) edgeElements.push(el);
      else nodeElements.push(el);
    }
    const hasCommunityNodes = nodeElements.some(
      (node) => Boolean(node && node.data && node.data.is_community)
    );
    const wasCommunityMode = Boolean(window.__netmedex_prev_has_community);
    const justExitedCommunityMode = wasCommunityMode && !hasCommunityNodes;
    window.__netmedex_prev_has_community = hasCommunityNodes;

    const addRule = (selector, style) => {
      if (!selector) return;
      new_stylesheet.push({ selector, style, _netmedex_dynamic: true });
    };
    const addChunkedIdRules = (ids, elementType, style) => {
      if (!ids || ids.length === 0) return;
      for (let i = 0; i < ids.length; i += CHUNK_SIZE) {
        const chunk = ids.slice(i, i + CHUNK_SIZE);
        const selector = chunk.map((id) => `${elementType}[id="${id}"]`).join(", ");
        addRule(selector, style);
      }
    };
    const SEMANTIC_EDGE_COLORS = {
      activation: "#28a745",
      inhibition: "#dc3545",
      regulation: "#0d6efd",
      treatment: "#6f42c1",
      interaction: "#b85000",
      cooccurrence: "#6c757d",
      neutral: "#94a3b8",
    };
    const semanticEdgeColor = (edgeData) => {
      const d = edgeData || {};
      if (d.edge_type === "node" || !d.primary_relation) return SEMANTIC_EDGE_COLORS.cooccurrence;
      let cat = null;
      if (typeof window.netmedexRelationCategory === "function") {
        cat = window.netmedexRelationCategory(d.primary_relation);
      } else {
        const r = String(d.primary_relation || "").toLowerCase().trim().replace(/[\s-]+/g, "_");
        if (r === "no_effect") cat = "neutral";
        else if (["inhibits", "decreases", "downregulates", "suppresses", "represses", "blocks", "attenuates", "reduces", "prevents", "reverses", "antagonizes"].includes(r)) cat = "inhibition";
        else if (["activates", "increases", "upregulates", "induces", "enhances", "promotes", "stimulates", "triggers", "accelerates"].includes(r)) cat = "activation";
        else if (["treats", "cures", "ameliorates", "alleviates", "relieves", "therapeutic", "causes", "leads_to", "results_in"].includes(r)) cat = "treatment";
        else if (["associated_with", "related_to", "correlates_with", "correlated_with", "interacts_with", "interacts", "binds_to", "co_occurs_with", "co_occurs", "complex_with", "complexes_with", "homolog_to"].includes(r)) cat = "interaction";
        else if (["co_mention", "cooccurrence", "node", "community", "semantic"].includes(r)) cat = "cooccurrence";
        else cat = "regulation";
      }
      return SEMANTIC_EDGE_COLORS[cat] || SEMANTIC_EDGE_COLORS.regulation;
    };
    const edgeDataById = new Map();
    for (const edge of edgeElements) {
      if (edge && edge.data && edge.data.id) edgeDataById.set(edge.data.id, edge.data);
    }

    // Always reset display & opacity before applying interactive highlights.
    addRule("node", { display: "element", opacity: 1, "text-opacity": 1 });
    addRule("edge", { display: "element", opacity: 1 });
    let searchSubnetworkNodes = null;
    let searchSubnetworkEdges = null;
    let focusedPathNodes = null;
    let focusedPathEdges = null;

    // Edge label display toggle state
    const showEdgeLabels = Array.isArray(edgeLabelToggle)
      ? edgeLabelToggle.includes("show_edge_labels")
      : (edgeLabelToggle === true || edgeLabelToggle === "show_edge_labels");

    // Visible Edge Types & Relationship Types state
    const isEdgeFilterProvided = Array.isArray(visibleEdgeTypes);
    const normalizedEdgeTypeFilter = new Set(
      (visibleEdgeTypes || []).map((t) => String(t).toLowerCase().trim().replace(/[\s-]+/g, "_"))
    );

    const hideEdgeIds = new Set();
    const hideNodeIds = new Set();
    // Edges the user filtered out by relation type (e.g. Causal Only). Search
    // anchors and path spotlights rescue other hidden edges, never these.
    const relationHiddenEdgeIds = new Set();

    if (hasCommunityNodes) {
      addRule("edge", {
        "curve-style": "bezier",
        "line-opacity": 0.9
      });
      addRule(":parent", {
        "z-compound-depth": "bottom"
      });
    }

    // 1) Evidence-strength filter: the slider value is the fraction of the
    //    weakest semantic edges to hide. evidence_rank (0 = weakest, computed
    //    server-side over the full graph by netmedex/edge_evidence.py) combines
    //    paper support, LLM confidence, cross-paper agreement and relation
    //    specificity. Older elements without a rank fall back to confidence.
    //    The share is taken of the semantic edges on screen: ranks over the
    //    whole network made "hide 25%" hide 22% of a question-focus view.
    const numericThreshold = Number(threshold) || 0;
    if (numericThreshold > 0 && !justExitedCommunityMode) {
      for (const id of netmedexWeakestEdges(edgeElements, numericThreshold)) {
        hideEdgeIds.add(id);
      }
    }

    // 2a) Node type filter
    const normalizedTypeFilter = new Set((visibleNodeTypes || []).map((t) => String(t).toLowerCase()));
    const ALL_KNOWN_NODE_TYPES = new Set([
      "gene", "disease", "chemical", "species", "cellline",
      "dnamutation", "proteinmutation", "snp", "community",
      "phenotype", "pathway", "cellularcomponent", "biologicalprocess"
    ]);
    const isShowAllNodeTypes = normalizedTypeFilter.size >= ALL_KNOWN_NODE_TYPES.size;

    // If "community" checkbox is unchecked, hide community bounding boxes
    if (!normalizedTypeFilter.has("community")) {
      addRule(":parent", {
        "background-opacity": 0,
        "border-width": 0,
        "border-opacity": 0,
        "label": "",
        "content": "",
        "text-opacity": 0,
        "padding": 0
      });
    }

    if (!isShowAllNodeTypes) {
      for (const node of nodeElements) {
        const data = node.data || {};
        const nodeId = data.id;
        if (!nodeId) continue;
        // Skip compound parent nodes from direct display:none here so children aren't hidden by accident
        if (data.is_community) continue;
        const nodeType = String(data.node_type || data.type || "").toLowerCase();
        if (!normalizedTypeFilter.has(nodeType)) {
          hideNodeIds.add(nodeId);
        }
      }
      for (const edge of edgeElements) {
        const data = edge.data || {};
        if (!data.id) continue;
        if (hideNodeIds.has(data.source) || hideNodeIds.has(data.target)) {
          hideEdgeIds.add(data.id);
        }
      }
    }

    // If all children in a community parent node are hidden, hide the parent compound box too
    if (hasCommunityNodes) {
      const parentToChildren = new Map();
      for (const node of nodeElements) {
        const data = node.data || {};
        if (data.parent && !data.is_community) {
          if (!parentToChildren.has(data.parent)) parentToChildren.set(data.parent, []);
          parentToChildren.get(data.parent).push(data.id);
        }
      }
      for (const [parentId, childIds] of parentToChildren.entries()) {
        const allChildrenHidden = childIds.every(cid => hideNodeIds.has(cid));
        if (allChildrenHidden) {
          hideNodeIds.add(parentId);
        }
      }
    }

    // 2b) Edge type & relation filter
    if (isEdgeFilterProvided) {
      for (const edge of edgeElements) {
        const data = edge.data || {};
        if (!data.id) continue;
        let rel = String(data.primary_relation || data.relation_display || "").toLowerCase().trim().replace(/[\s-]+/g, "_");
        let et = String(data.edge_type || data.type || "").toLowerCase().trim();
        if (!rel || rel === "unknown" || rel === "n/a") {
          rel = et === "community" ? "community" : "co_mention";
        }
        const isRelationMatch = normalizedEdgeTypeFilter.has(rel);
        const isLegacyMatch =
          (et === "semantic" && normalizedEdgeTypeFilter.has("semantic")) ||
          ((et === "node" || et === "cooccurrence") && (normalizedEdgeTypeFilter.has("node") || normalizedEdgeTypeFilter.has("cooccurrence") || normalizedEdgeTypeFilter.has("co_mention"))) ||
          (et === "community" && normalizedEdgeTypeFilter.has("community"));
        if (!isRelationMatch && !isLegacyMatch) {
          hideEdgeIds.add(data.id);
          relationHiddenEdgeIds.add(data.id);
        }
      }
    }

    // 2c) Timeline & Citation Focus filter (Emerging <= 3 yrs / High-Impact >= 20 cites)
    //     + Publication Year RangeSlider filter
    let graphMinYear = Infinity;
    let graphMaxYear = -Infinity;
    for (const edge of edgeElements) {
      const d = edge.data || {};
      const yMin = Number(d.min_year || d.max_year || 0);
      const yMax = Number(d.max_year || d.min_year || 0);
      if (yMin > 0 && yMin < graphMinYear) graphMinYear = yMin;
      if (yMax > 0 && yMax > graphMaxYear) graphMaxYear = yMax;
    }
    const hasGraphYears = Number.isFinite(graphMinYear) && Number.isFinite(graphMaxYear);
    const yrRangeActive =
      hasGraphYears &&
      Array.isArray(yearRange) &&
      yearRange.length === 2 &&
      (Number(yearRange[0]) > graphMinYear || Number(yearRange[1]) < graphMaxYear);

    const yearStatusEl = document.getElementById("graph-year-range-status");
    if (yearStatusEl) {
      if (!hasGraphYears) {
        yearStatusEl.textContent = "No publication years in this graph (re-run search to fetch years).";
      } else if (yrRangeActive) {
        yearStatusEl.textContent = `Showing edges from ${yearRange[0]} – ${yearRange[1]} (full span: ${graphMinYear} – ${graphMaxYear})`;
      } else {
        yearStatusEl.textContent = `All years (${graphMinYear} – ${graphMaxYear})`;
      }
    }

    let yearHiddenCount = 0;
    if (yrRangeActive) {
      const selMin = Number(yearRange[0]);
      const selMax = Number(yearRange[1]);
      for (const edge of edgeElements) {
        const data = edge.data || {};
        if (!data.id || hideEdgeIds.has(data.id)) continue;
        const yMin = Number(data.min_year || data.max_year || 0);
        const yMax = Number(data.max_year || data.min_year || 0);
        // Hide if edge has no year or its [yMin, yMax] does not overlap [selMin, selMax]
        if (!yMax || yMax < selMin || yMin > selMax) {
          hideEdgeIds.add(data.id);
          relationHiddenEdgeIds.add(data.id);
          yearHiddenCount += 1;
        }
      }
    }

    if (activeTimelineMode === "emerging" || activeTimelineMode === "high_impact") {
      const curYear = new Date().getFullYear();
      const recentCutoff = (hasGraphYears ? graphMaxYear : curYear) - 2;
      for (const edge of edgeElements) {
        const data = edge.data || {};
        if (!data.id || hideEdgeIds.has(data.id)) continue;
        if (activeTimelineMode === "emerging") {
          const yr = Number(data.max_year || 0);
          if (!yr || yr < recentCutoff) {
            hideEdgeIds.add(data.id);
            relationHiddenEdgeIds.add(data.id);
            yearHiddenCount += 1;
          }
        } else if (activeTimelineMode === "high_impact") {
          const cites = Number(data.total_citations || 0);
          if (cites < 20) {
            hideEdgeIds.add(data.id);
            relationHiddenEdgeIds.add(data.id);
            yearHiddenCount += 1;
          }
        }
      }
    }

    if (yearStatusEl && hasGraphYears && (yrRangeActive || activeTimelineMode !== "all")) {
      const visibleNow = edgeElements.filter((e) => e.data && e.data.id && !hideEdgeIds.has(e.data.id)).length;
      const rangeStr = yrRangeActive ? `${yearRange[0]}–${yearRange[1]}` : `${graphMinYear}–${graphMaxYear}`;
      yearStatusEl.textContent = `Showing ${visibleNow}/${edgeElements.length} edges (${rangeStr} · ${yearHiddenCount} filtered out)`;
    }

    // 3a) Orphan-node hiding: hide any node that has zero visible connecting edges
    //     (whether disconnected originally or orphaned by relation / type / strength filters),
    //     as long as at least one visible edge remains in the graph.
    if (edgeElements.length > 0 && !justExitedCommunityMode) {
      const nodeVisibleEdgeCount = new Map();
      for (const node of nodeElements) {
        const d = node.data || {};
        const id = d.id;
        if (id && !d.is_community && !hideNodeIds.has(id)) {
          nodeVisibleEdgeCount.set(id, 0);
        }
      }
      let totalVisibleEdges = 0;
      for (const edge of edgeElements) {
        const data = edge.data || {};
        const src = data.source;
        const tgt = data.target;
        if (!src || !tgt || !data.id) continue;
        if (!hideEdgeIds.has(data.id) && !hideNodeIds.has(src) && !hideNodeIds.has(tgt)) {
          totalVisibleEdges += 1;
          if (nodeVisibleEdgeCount.has(src)) nodeVisibleEdgeCount.set(src, nodeVisibleEdgeCount.get(src) + 1);
          if (nodeVisibleEdgeCount.has(tgt)) nodeVisibleEdgeCount.set(tgt, nodeVisibleEdgeCount.get(tgt) + 1);
        }
      }
      if (totalVisibleEdges > 0) {
        for (const [nodeId, visibleCount] of nodeVisibleEdgeCount) {
          if (visibleCount === 0) {
            hideNodeIds.add(nodeId);
          }
        }
      }
    }

    // 3b) Edge label display toggle: hide label and background when disabled
    if (!showEdgeLabels) {
      addRule("edge", {
        "label": "",
        "content": "",
        "text-background-opacity": 0,
      });
    }
    addRule("edge.netmedex-edge-hover, edge:selected", {
      "label": "data(relation_display)",
      "min-zoomed-font-size": 0,
      "line-opacity": 1,
      "text-background-opacity": 0.95,
      "z-index": 9990,
    });

    // 3) Search highlight
    const normalizeText = (txt) => String(txt || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    const SYNONYM_MAP = {
      metformin: ["glucophage", "dimethylbiguanide"],
      t2dm: ["type2diabetes", "type2diabetesmellitus", "diabetesmellitustype2"],
      diabetes: ["diabetesmellitus", "dm"],
      covid19: ["sarscov2", "coronavirusdisease2019", "covid"],
      egfr: ["erb1", "epidermalgrowthfactorreceptor"],
      tp53: ["p53", "tumorproteinp53"],
    };
    const buildQueryCandidates = (query) => {
      const q = normalizeText(query);
      if (!q) return [];
      const out = new Set([q]);
      const aliases = SYNONYM_MAP[q] || [];
      for (const alias of aliases) out.add(normalizeText(alias));
      for (const [base, list] of Object.entries(SYNONYM_MAP)) {
        if (list.map(normalizeText).includes(q)) out.add(base);
      }
      return Array.from(out).filter(Boolean);
    };

    // Segment-aware label matching: split at non-alnum boundaries to avoid false positives
    // e.g. "COVID-19" segments to ["covid","19"] so "id1" no longer matches it.
    // For long candidates (≥5 chars) also allow full-strip substring as fallback
    // to keep compound IDs like "SARS-CoV-2" matchable via "sarscov2".
    const matchLabelCandidate = (text, candidate) => {
      const segs = String(text || "").toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
      if (segs.some((s) => s === candidate || s.startsWith(candidate))) return true;
      if (candidate.length >= 5) {
        const stripped = segs.join("");
        if (stripped.includes(candidate)) return true;
      }
      return false;
    };

    const arrowMatch = String(searchQuery || "").match(/^(.+?)\s*(?:->|→)\s*(.+)$/);
    const isDirectedSearch = Boolean(arrowMatch);
    const rawTerms = isDirectedSearch
      ? [arrowMatch[1].trim(), arrowMatch[2].trim()].filter(Boolean)
      : String(searchQuery || "").split(",").map((t) => t.trim()).filter(Boolean);
    const TYPE_EXPAND_TOP_N = 20;

    // Separate @Type tokens (e.g. @Gene, @Gene:gut) from regular keyword terms
    const typeTerms = [];
    const regularTerms = [];
    for (const term of rawTerms) {
      if (term.startsWith("@")) {
        const atPart = term.slice(1);
        const colonIdx = atPart.indexOf(":");
        typeTerms.push(colonIdx !== -1
          ? { nodeType: atPart.slice(0, colonIdx).toLowerCase(), nameFilter: normalizeText(atPart.slice(colonIdx + 1)) }
          : { nodeType: atPart.toLowerCase(), nameFilter: null }
        );
      } else {
        regularTerms.push(term);
      }
    }

    const anchorNodeIds = new Set();
    const directedSourceIds = new Set();
    const directedTargetIds = new Set();

    // Anchor nodes from regular keyword terms (unchanged logic)
    for (let tIdx = 0; tIdx < regularTerms.length; tIdx++) {
      const term = regularTerms[tIdx];
      const candidates = buildQueryCandidates(term);
      if (candidates.length === 0) continue;
      for (const node of nodeElements) {
        const data = node.data || {};
        const nodeId = data.id;
        if (!nodeId) continue;
        const aliasesStr = Array.isArray(data.aliases) ? data.aliases.join(" ") : (data.aliases || "");
        if (candidates.some((q) => matchLabelCandidate(data.label || "", q) || matchLabelCandidate(data.standardized_id || "", q) || matchLabelCandidate(aliasesStr, q))) {
          anchorNodeIds.add(nodeId);
          if (isDirectedSearch) {
            if (tIdx === 0) directedSourceIds.add(nodeId);
            else if (tIdx === 1) directedTargetIds.add(nodeId);
          }
        }
      }
    }

    // A cleared search zooms again the next time the same term is searched.
    if (regularTerms.length === 0) window._netmedexSearchZoomKey = null;

    // Expansion mode: keyword terms exist OR any @Type has a name filter
    const isExpansionMode = regularTerms.length > 0 || typeTerms.some((t) => t.nameFilter !== null);
    // Pure-highlight set: only populated when @Type used alone (no keywords, no name filter)
    const typeHighlightIds = new Set();

    for (const { nodeType, nameFilter } of typeTerms) {
      const typeCandidates = [];
      for (const node of nodeElements) {
        const data = node.data || {};
        const nodeId = data.id;
        if (!nodeId) continue;
        if (String(data.node_type || "").toLowerCase() !== nodeType) continue;
        if (nameFilter) {
          const label = normalizeText(data.label || "");
          const stdId = normalizeText(data.standardized_id || "");
          if (!label.includes(nameFilter) && !stdId.includes(nameFilter)) continue;
        }
        typeCandidates.push({ nodeId, pmidCount: Array.isArray(data.pmids) ? data.pmids.length : 0 });
      }
      if (typeCandidates.length === 0) continue;
      typeCandidates.sort((a, b) => b.pmidCount - a.pmidCount);

      if (isExpansionMode) {
        // Anchor mode: name-filtered → all matches; bare @Type → Top-N by PMID count
        const limit = nameFilter !== null ? typeCandidates.length : TYPE_EXPAND_TOP_N;
        for (const { nodeId } of typeCandidates.slice(0, limit)) {
          anchorNodeIds.add(nodeId);
        }
      } else {
        // Pure highlight mode: no dimming, purple border only
        for (const { nodeId } of typeCandidates) {
          typeHighlightIds.add(nodeId);
        }
      }
    }

    // Auto-reveal: if any node matched the search query, unhide it and its incident edges even if filtered
    for (const nodeId of anchorNodeIds) {
      hideNodeIds.delete(nodeId);
    }
    for (const nodeId of typeHighlightIds) {
      hideNodeIds.delete(nodeId);
    }
    for (const node of nodeElements) {
      const data = node.data || {};
      if (data.parent && (anchorNodeIds.has(data.id) || typeHighlightIds.has(data.id))) {
        hideNodeIds.delete(data.parent);
      }
    }
    for (const edge of edgeElements) {
      const data = edge.data || {};
      if (!data.id) continue;
      if (anchorNodeIds.has(data.source) || anchorNodeIds.has(data.target) || typeHighlightIds.has(data.source) || typeHighlightIds.has(data.target)) {
        if (!hideNodeIds.has(data.source) && !hideNodeIds.has(data.target) && !relationHiddenEdgeIds.has(data.id)) {
          hideEdgeIds.delete(data.id);
        }
      }
    }

    addChunkedIdRules(Array.from(hideNodeIds), "node", { display: "none" });
    addChunkedIdRules(Array.from(hideEdgeIds), "edge", { display: "none" });

    if (anchorNodeIds.size > 0) {
      // Always compute neighbours (used as fallback when no path found)
      const neighborNodeIds = new Set(anchorNodeIds);
      const focusEdgeIds = new Set();
      for (const edge of edgeElements) {
        const data = edge.data || {};
        const edgeId = data.id;
        if (!edgeId || hideEdgeIds.has(edgeId)) continue;
        if (anchorNodeIds.has(data.source) || anchorNodeIds.has(data.target)) {
          focusEdgeIds.add(edgeId);
          if (!hideNodeIds.has(data.source)) neighborNodeIds.add(data.source);
          if (!hideNodeIds.has(data.target)) neighborNodeIds.add(data.target);
        }
      }

      // When 2+ anchors exist, attempt BFS shortest paths between every pair
      let pathMode = false;
      const allPathNodes = new Set(anchorNodeIds);
      const allPathEdges = new Set();

      if (anchorNodeIds.size >= 2) {
        // Build weighted adjacency list; cost = 1 / weight so high-NPMI edges are preferred
        const adj = new Map();
        const nodeTypeById = new Map();
        for (const node of nodeElements) {
          const d = node.data || {};
          const id = d.id;
          if (id && !hideNodeIds.has(id)) {
            adj.set(id, []);
            nodeTypeById.set(id, String(d.node_type || "").toLowerCase());
          }
        }
        for (const edge of edgeElements) {
          const d = edge.data || {};
          if (!d.id || hideEdgeIds.has(d.id)) continue;
          if (adj.has(d.source) && adj.has(d.target)) {
            const cost = 1 / Math.max(Number(d.weight) || 1, 0.1);
            const isDir = Boolean(d.is_directional || (d.target_arrow_shape && d.target_arrow_shape !== "none"));
            adj.get(d.source).push({ id: d.target, edgeId: d.id, cost });
            if (!isDirectedSearch || !isDir) {
              adj.get(d.target).push({ id: d.source, edgeId: d.id, cost: isDirectedSearch ? cost + 0.2 : cost });
            }
          }
        }

        const labelById = new Map();
        for (const node of nodeElements) {
          const d = node.data || {};
          if (d.id) labelById.set(d.id, d.label || d.name || d.id);
        }
        const discoveredTriadPaths = [];

        // Dijkstra between every pair of anchor nodes (with optional direct-edge masking)
        const dijkstra = (src, tgt, ignoreDirectEdge = false) => {
          const dist = new Map([[src, 0]]);
          const prev = new Map([[src, null]]);
          const pq = [[0, src]]; // [dist, nodeId]
          while (pq.length > 0) {
            // Extract minimum-distance entry
            let minIdx = 0;
            for (let k = 1; k < pq.length; k++) {
              if (pq[k][0] < pq[minIdx][0]) minIdx = k;
            }
            const [d, u] = pq.splice(minIdx, 1)[0];
            if (u === tgt) break;
            if (d > (dist.get(u) ?? Infinity)) continue;
            for (const { id: v, edgeId, cost } of (adj.get(u) || [])) {
              if (ignoreDirectEdge && ((u === src && v === tgt) || (u === tgt && v === src))) {
                continue;
              }
              if (v !== src && v !== tgt && nodeTypeById.get(v) === "species") {
                continue;
              }
              const nd = d + cost;
              if (nd < (dist.get(v) ?? Infinity)) {
                dist.set(v, nd);
                prev.set(v, { prev: u, edgeId });
                pq.push([nd, v]);
              }
            }
          }
          if (!dist.has(tgt)) return false;
          const pathNodes = [];
          const pathEdges = [];
          let cur = tgt;
          while (prev.has(cur) && prev.get(cur) !== null) {
            allPathNodes.add(cur);
            pathNodes.push(cur);
            const { prev: p, edgeId } = prev.get(cur);
            if (edgeId) {
              allPathEdges.add(edgeId);
              pathEdges.push(edgeId);
            }
            cur = p;
          }
          pathNodes.push(src);
          pathNodes.reverse();
          pathEdges.reverse();
          if (pathNodes.length >= 3) {
            discoveredTriadPaths.push({
              path: pathNodes,
              names: pathNodes.map((nid) => labelById.get(nid) || nid),
              edge_ids: pathEdges,
              hop_count: pathNodes.length - 1,
            });
          }
          return true;
        };

        // Triad Bridge Finder: even when src and tgt are directly connected (1-hop),
        // also surface top common 2-hop intermediate bridges (src -- B -- tgt), or
        // a direct-edge-masked indirect path if no 2-hop common neighbor exists.
        const MAX_PAIR_BRIDGES = 3;
        const addTriadBridges = (src, tgt) => {
          const srcNeighbors = new Map();
          let hasDirect = false;
          for (const entry of (adj.get(src) || [])) {
            if (entry.id === tgt) hasDirect = true;
            else srcNeighbors.set(entry.id, entry);
          }
          const candidates = [];
          for (const [b, srcEntry] of srcNeighbors.entries()) {
            if (b === src || b === tgt) continue;
            if (nodeTypeById.get(b) === "species") continue;
            const tgtEntry = (adj.get(b) || []).find((e) => e.id === tgt);
            if (!tgtEntry) continue;
            const deg = (adj.get(b) || []).length;
            const hubPenalty = 0.15 * Math.log1p(deg);
            const score = srcEntry.cost + tgtEntry.cost + hubPenalty;
            candidates.push({ b, edge1: srcEntry.edgeId, edge2: tgtEntry.edgeId, score });
          }
          if (candidates.length > 0) {
            candidates.sort((a, c) => a.score - c.score);
            for (const cand of candidates.slice(0, MAX_PAIR_BRIDGES)) {
              allPathNodes.add(cand.b);
              if (cand.edge1) allPathEdges.add(cand.edge1);
              if (cand.edge2) allPathEdges.add(cand.edge2);
              const triadNodes = [src, cand.b, tgt];
              discoveredTriadPaths.push({
                path: triadNodes,
                names: triadNodes.map((nid) => labelById.get(nid) || nid),
                edge_ids: [cand.edge1, cand.edge2].filter(Boolean),
                hop_count: 2,
              });
            }
            return true;
          }
          if (hasDirect) {
            return dijkstra(src, tgt, true);
          }
          return false;
        };

        const anchorList = Array.from(anchorNodeIds);
        if (isDirectedSearch && directedSourceIds.size > 0 && directedTargetIds.size > 0) {
          for (const src of directedSourceIds) {
            for (const tgt of directedTargetIds) {
              if (src === tgt) continue;
              const foundShortest = dijkstra(src, tgt, false);
              const foundBridges = enableTriadBridges ? addTriadBridges(src, tgt) : false;
              if (foundShortest || foundBridges) pathMode = true;
            }
          }
        } else {
          for (let i = 0; i < anchorList.length; i++) {
            for (let j = i + 1; j < anchorList.length; j++) {
              const foundShortest = dijkstra(anchorList[i], anchorList[j], false);
              const foundBridges = enableTriadBridges ? addTriadBridges(anchorList[i], anchorList[j]) : false;
              if (foundShortest || foundBridges) pathMode = true;
            }
          }
        }

        // Render interactive clickable A → B → C path pills in #search-bridge-status
        const bridgeStatusEl = document.getElementById("search-bridge-status");
        if (bridgeStatusEl) {
          bridgeStatusEl.replaceChildren();
          if (discoveredTriadPaths.length > 0) {
            const seenLabels = new Set();
            const uniqueTriadPaths = [];
            for (const p of discoveredTriadPaths) {
              const key = p.names.join(" -> ");
              if (!seenLabels.has(key)) {
                seenLabels.add(key);
                uniqueTriadPaths.push(p);
              }
            }
            const headerSpan = document.createElement("div");
            headerSpan.className = "mb-1 fw-bold";
            headerSpan.textContent = isDirectedSearch
              ? `🎯 Directed Paths A → B (${uniqueTriadPaths.length}) — click to spotlight on canvas:`
              : `🔗 Triad Paths (${uniqueTriadPaths.length}) — click to spotlight on canvas:`;
            bridgeStatusEl.appendChild(headerSpan);

            const pillWrap = document.createElement("div");
            pillWrap.className = "d-flex flex-wrap gap-1";

            if (uniqueTriadPaths.length > 1) {
              const allBtn = document.createElement("button");
              allBtn.type = "button";
              allBtn.className = "btn btn-sm btn-outline-primary path-focus-btn py-0 px-2";
              allBtn.style.fontSize = "0.72rem";
              allBtn.style.borderRadius = "999px";
              allBtn.dataset.pathJson = JSON.stringify(uniqueTriadPaths);
              allBtn.textContent = `All (${uniqueTriadPaths.length}) Paths`;
              pillWrap.appendChild(allBtn);
            }

            for (const p of uniqueTriadPaths) {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = "btn btn-sm btn-outline-warning text-dark path-focus-btn py-0 px-2";
              btn.style.fontSize = "0.72rem";
              btn.style.borderRadius = "999px";
              btn.dataset.pathJson = JSON.stringify(p);
              btn.textContent = netmedexChainLabel(netmedexChatGraph(), p.path || [], p.names);
              pillWrap.appendChild(btn);
            }
            const activeJson = window._netmedexActivePathJson;
            pillWrap.querySelectorAll(".path-focus-btn").forEach((btn) => {
              const on = Boolean(activeJson) && btn.dataset.pathJson === activeJson;
              btn.classList.toggle("active", on);
              btn.setAttribute("aria-pressed", on ? "true" : "false");
            });
            bridgeStatusEl.appendChild(pillWrap);
          } else if (pathMode && anchorNodeIds.size >= 2) {
            bridgeStatusEl.textContent = "ℹ️ Direct link only in current view (click edge → 'Find Bridges' to search full graph).";
          }
        }
      }

      addRule("node", { opacity: 0.15, "text-opacity": 0.12 });
      addRule("edge", { opacity: 0.06 });

      if (pathMode) {
        searchSubnetworkNodes = new Set(allPathNodes);
        searchSubnetworkEdges = new Set(allPathEdges);
        const firstAnchor = Array.from(anchorNodeIds)[0];
        if (firstAnchor && !activeRootIds.includes(firstAnchor)) activeRootIds.push(firstAnchor);
        // Path mode: show only nodes/edges on shortest & triad bridge paths
        addChunkedIdRules(Array.from(allPathNodes), "node", {
          opacity: 1,
          "text-opacity": 1,
          "font-weight": "bold",
          "z-index": 9990,
        });
        // Anchor nodes: glowing cyan/orange border
        addChunkedIdRules(Array.from(anchorNodeIds), "node", {
          "border-width": 6,
          "border-color": "#06b6d4",
          "border-opacity": 1,
          "overlay-opacity": 0,
          "underlay-color": "#06b6d4",
          "underlay-opacity": 0.45,
          "underlay-padding": 8,
        });
        // Intermediate bridge nodes: glowing amber border + halo so A→B→C stands out immediately
        const intermediates = Array.from(allPathNodes).filter((n) => !anchorNodeIds.has(n));
        if (intermediates.length > 0) {
          addChunkedIdRules(intermediates, "node", {
            "border-width": 6,
            "border-color": "#f59e0b",
            "border-opacity": 1,
            "overlay-opacity": 0,
            "underlay-color": "#f59e0b",
            "underlay-opacity": 0.5,
            "underlay-padding": 10,
          });
        }
        // Path edges: keep each edge's Relationship Type color while emphasizing with
        // thicker stroke and a warm amber underlay halo so the path pops unmistakably.
        const searchEdgesByColor = new Map();
        for (const eid of allPathEdges) {
          const c = semanticEdgeColor(edgeDataById.get(eid));
          if (!searchEdgesByColor.has(c)) searchEdgesByColor.set(c, []);
          searchEdgesByColor.get(c).push(eid);
        }
        for (const [semColor, eids] of searchEdgesByColor.entries()) {
          addChunkedIdRules(eids, "edge", {
            opacity: 1,
            "line-color": semColor,
            "target-arrow-color": semColor,
            "source-arrow-color": semColor,
            "underlay-color": "#fbbf24",
            "underlay-opacity": 0.24,
            "underlay-padding": 4,
            width: 5,
            "z-index": 9989,
          });
        }
      } else {
        searchSubnetworkNodes = new Set(neighborNodeIds);
        searchSubnetworkEdges = new Set(focusEdgeIds);
        for (const aid of anchorNodeIds) {
          if (!activeRootIds.includes(aid)) activeRootIds.push(aid);
        }
        const bridgeStatusEl = document.getElementById("search-bridge-status");
        if (bridgeStatusEl) bridgeStatusEl.replaceChildren();
        // Fallback: neighbour mode (single anchor, or no path found between anchors)
        addChunkedIdRules(Array.from(neighborNodeIds), "node", { opacity: 1, "text-opacity": 1 });
        addChunkedIdRules(Array.from(anchorNodeIds), "node", {
          "border-width": 3,
          "border-color": "#ff6b00",
          "border-opacity": 1,
        });
        addChunkedIdRules(Array.from(focusEdgeIds), "edge", { opacity: 0.95 });
      }

      // Smoothly animate & focus Cytoscape view on searched or connected anchor + bridge nodes.
      // Only when the search itself changes: filters re-run on every tap, and
      // zooming each time pulled the camera back to the search on any click.
      const searchZoomKey = regularTerms.join("|") + "#" + Array.from(anchorNodeIds).sort().join("|");
      const searchChanged = window._netmedexSearchZoomKey !== searchZoomKey;
      window._netmedexSearchZoomKey = searchZoomKey;
      if (anchorNodeIds.size > 0 && regularTerms.length > 0 && searchChanged) {
        setTimeout(function () {
          try {
            const cyEl = document.getElementById('cy');
            if (cyEl && netmedexChatGraph()) {
              const focusIds = pathMode && allPathNodes.size > 0 ? Array.from(allPathNodes) : Array.from(anchorNodeIds);
              const selector = focusIds.map(function (nid) {
                return 'node[id = "' + String(nid).replace(/"/g, '\\"') + '"]';
              }).join(', ');
              if (selector) {
                const collection = netmedexChatGraph().$(selector);
                if (collection && collection.length > 0) {
                  netmedexFocusCollection(netmedexChatGraph(), collection, 100);
                }
              }
            }
          } catch (err) { }
        }, 120);
      }
    } else {
      const bridgeStatusEl = document.getElementById("search-bridge-status");
      if (bridgeStatusEl) bridgeStatusEl.replaceChildren();
    }

    // 3b) @Type pure-highlight mode (no dimming — just purple border on type-matched nodes)
    if (typeHighlightIds.size > 0 && anchorNodeIds.size === 0) {
      addChunkedIdRules(Array.from(typeHighlightIds), "node", {
        "border-width": 3,
        "border-color": "#a855f7",
        "border-opacity": 1,
      });
    }

    netmedexBindPathReset();

    // 3b) Mark the last *unpinned* batch of nodes / links added to the network (Expand,
    //     Connect, Find Bridges, chat paths) so new entries are easy to spot.
    //     Pinned batches lose the ephemeral ring and are preserved by Undo.
    {
      const unpinnedHistory = Array.isArray(expandHistory)
        ? expandHistory.filter((h) => h && !h.pinned)
        : [];
      const last = unpinnedHistory.length ? unpinnedHistory[unpinnedHistory.length - 1] : null;
      const present = new Set(nodeElements.map((n) => (n.data || {}).id).concat(edgeElements.map((e) => (e.data || {}).id)));
      const newNodes = last ? (last.nodes || []).filter((id) => present.has(id)) : [];
      const newEdges = last ? (last.edges || []).filter((id) => present.has(id)) : [];
      if (newNodes.length) {
        // Same mark as the legend's "Newly added": a green dashed ring around the node
        // (Cytoscape outline, drawn outside the border), so the node keeps its own border.
        addChunkedIdRules(newNodes, "node", NETMEDEX_NEW_NODE_RING);
      }
      if (newEdges.length) {
        addChunkedIdRules(newEdges, "edge", {
          "line-style": "dashed", "line-dash-pattern": [8, 5],
          "underlay-color": "#34d399", "underlay-opacity": 0.4, "underlay-padding": 5,
        });
      }
      const legendNew = document.getElementById("legend-new-added");
      if (legendNew) legendNew.classList.toggle("show", newNodes.length + newEdges.length > 0);
      const undoBtn = document.getElementById("canvas-undo-btn");
      if (undoBtn) {
        undoBtn.classList.toggle("show", Boolean(last));
        if (last) {
          const rawLbl = String(last.label || "last addition").trim();
          const shortLbl = rawLbl.length > 20 ? rawLbl.slice(0, 19) + "…" : rawLbl;
          undoBtn.title = `Undo "${rawLbl}" (${newNodes.length} node(s), ${newEdges.length} edge(s))`;
          undoBtn.innerHTML = `<i class="bi bi-arrow-counterclockwise me-1"></i>Undo: ${shortLbl.replace(/[<>&]/g, "")}`;
        }
      }
    }

    // 4) 2-Hop & Topology Path Highlighting
    // Match by node label, name, or id so the lookup is immune to
    // community-suffix mismatches between the pickled graph and the displayed graph.
    const pathData = Array.isArray(twohopPaths) ? twohopPaths : [];
    // Find Bridges paths are added to the network and emphasised in place: the
    // rest of the graph stays as it is and the camera does not zoom to the path.
    const keepContext = pathData.length > 0 && pathData.every((p) => p && p.keep_context);
    const pathGraph = netmedexChatGraph();
    // Clearing a path highlight (any tap does) leaves the camera where it is.
    const pathZoomKey = JSON.stringify(pathData.map((p) => (p && (p.path || p.names)) || p));
    const pathChanged = window._netmedexPathZoomKey !== pathZoomKey;
    window._netmedexPathZoomKey = pathZoomKey;
    const syncInferredGapEdges = (specs) => {
      const cy = netmedexChatGraph();
      if (!cy) return;
      try {
        cy.batch(function () {
          cy.edges("[?is_inferred_gap]").remove();
          if (!Array.isArray(specs) || !specs.length) return;
          for (const sp of specs) {
            if (!cy.getElementById(sp.source).length || !cy.getElementById(sp.target).length) continue;
            if (cy.getElementById(sp.id).length) continue;
            cy.add({
              group: "edges",
              data: {
                id: sp.id,
                source: sp.source,
                target: sp.target,
                is_inferred_gap: true,
                inferred_label: sp.label,
              },
            });
          }
        });
      } catch (err) { }
    };

    if (pathData.length === 0) {
      document.querySelectorAll(".path-focus-btn.active").forEach((b) => { b.classList.remove("active"); b.setAttribute("aria-pressed", "false"); });
      syncInferredGapEdges([]);
    }
    if (pathData.length > 0) {
      // Undo may leave earlier bridges active. Match raw IDs even after a layout rebuild.
      const bridgeKeys = new Set(pathData
        .filter(p => p && p.is_bridge_addition && Array.isArray(p.raw))
        .map(p => JSON.stringify(p.raw)));
      document.querySelectorAll("#question-bridges .path-focus-btn").forEach(button => {
        const payload = JSON.parse(button.dataset.pathJson);
        const routes = Array.isArray(payload) ? payload : [payload];
        const active = routes.every(p => bridgeKeys.has(JSON.stringify(p.raw)));
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
      });
      // Build label / name / id → Cytoscape node ID map from ALL current elements
      // (so even nodes filtered by slider/type are rescued and shown when part of an explicit path)
      const labelToId = new Map();
      const allCyNodeIds = new Set();
      for (const node of nodeElements) {
        const d = node.data || {};
        const nid = d.id;
        if (!nid) continue;
        allCyNodeIds.add(String(nid));
        if (d.label) labelToId.set(String(d.label).toLowerCase().trim(), nid);
        if (d.name) labelToId.set(String(d.name).toLowerCase().trim(), nid);
        labelToId.set(String(nid).toLowerCase().trim(), nid);
      }

      const bridgeNodeIds = new Set();
      const backboneNodeIds = new Set();
      const bridgeAddNodeIds = new Set();
      const pathNodeIds = new Set();
      const pathEdgePairs = new Set();
      const backboneEdgePairs = new Set();
      const bridgeAddEdgePairs = new Set();
      const explicitEdgeIds = new Set();
      const bridgeAddExplicitEdgeIds = new Set();
      const chatOrderedPairs = [];

      for (const rawItem of pathData) {
        // Support both structured {path: [...], names: [...], edge_ids: [...]} and raw array ["A", "B", "C"]
        const p = Array.isArray(rawItem) ? { path: rawItem, names: rawItem } : (rawItem || {});
        const isBridgeAdd = Boolean(p.is_bridge_addition || p.source === "edge_bridge");
        const rawPath = Array.isArray(p.path) ? p.path : [];
        const rawNames = Array.isArray(p.names) ? p.names : [];
        const stepCount = Math.max(rawPath.length, rawNames.length);
        const cyIds = [];

        for (let k = 0; k < stepCount; k++) {
          let resolved = null;
          if (k < rawPath.length && rawPath[k] != null) {
            const pid = String(rawPath[k]).trim();
            if (allCyNodeIds.has(pid)) {
              resolved = pid;
            } else {
              resolved = labelToId.get(pid.toLowerCase()) || null;
            }
          }
          if (!resolved && k < rawNames.length && rawNames[k] != null) {
            const nm = String(rawNames[k]).toLowerCase().trim();
            resolved = labelToId.get(nm) || null;
          }
          if (resolved && (cyIds.length === 0 || cyIds[cyIds.length - 1] !== resolved)) {
            cyIds.push(resolved);
          }
        }

        if (cyIds.length === 0) continue;

        if (cyIds[0] && !isBridgeAdd && !activeRootIds.includes(cyIds[0])) {
          activeRootIds.push(cyIds[0]);
        }

        for (const id of cyIds) {
          pathNodeIds.add(id);
          if (!isBridgeAdd) backboneNodeIds.add(id);
          hideNodeIds.delete(id);
        }

        if (p.edge_id && !relationHiddenEdgeIds.has(p.edge_id)) {
          explicitEdgeIds.add(p.edge_id);
          if (isBridgeAdd) bridgeAddExplicitEdgeIds.add(p.edge_id);
          hideEdgeIds.delete(p.edge_id);
        }
        if (Array.isArray(p.edge_ids)) {
          for (const eid of p.edge_ids) {
            if (relationHiddenEdgeIds.has(eid)) continue;
            explicitEdgeIds.add(eid);
            if (isBridgeAdd) bridgeAddExplicitEdgeIds.add(eid);
            hideEdgeIds.delete(eid);
          }
        }

        // Bridge nodes: all middle positions (for 3+ nodes in chain A -> B -> C)
        if (cyIds.length >= 3) {
          for (let i = 1; i < cyIds.length - 1; i++) {
            bridgeNodeIds.add(cyIds[i]);
            if (isBridgeAdd) bridgeAddNodeIds.add(cyIds[i]);
          }
        }

        // Edge pairs using the resolved Cytoscape IDs (matches edge data.source/target)
        if (cyIds.length >= 2) {
          for (let i = 0; i < cyIds.length - 1; i++) {
            const k1 = `${cyIds[i]}|${cyIds[i + 1]}`;
            const k2 = `${cyIds[i + 1]}|${cyIds[i]}`;
            pathEdgePairs.add(k1);
            pathEdgePairs.add(k2);
            if (p.source === "chat_text") {
              chatOrderedPairs.push({ source: cyIds[i], target: cyIds[i + 1] });
            }
            if (isBridgeAdd) {
              bridgeAddEdgePairs.add(k1);
              bridgeAddEdgePairs.add(k2);
            } else {
              backboneEdgePairs.add(k1);
              backboneEdgePairs.add(k2);
            }
          }
        }
      }

      if (pathNodeIds.size > 0) {
        // Deeply dim all non-path nodes and edges so the focused path pops off the
        // screen, except for paths added in place (Find Bridges), which keep the
        // network around them.
        if (!keepContext) {
          // Disable pointer/box-select events and suppress expand-history mint underlays &
          // stale :selected red overlays on deeply dimmed background elements
          // (Cytoscape underlays/overlays do not scale with element opacity).
          addRule("node", { opacity: 0.06, "text-opacity": 0.04, "underlay-opacity": 0, "overlay-opacity": 0, events: "no" });
          addRule("edge", { opacity: 0.015, "underlay-opacity": 0, "overlay-opacity": 0, events: "no" });
        }

        // Restore full opacity, visibility, interactivity, and prominent typography for all path nodes
        addChunkedIdRules(Array.from(pathNodeIds), "node", {
          display: "element",
          events: "yes",
          opacity: 1,
          "text-opacity": 1,
          "font-size": 16,
          "font-weight": "bold",
          "color": "#0f172a",
          "text-valign": "bottom",
          "text-margin-y": 8,
          "text-background-opacity": 1,
          "text-background-color": "#ffffff",
          "text-background-padding": 4,
          "text-background-shape": "roundrectangle",
          "z-index": 9999,
        });

        // Bridge nodes: crisp solid amber border + subtle glow (override any dashed/underlay from expand-history)
        if (bridgeNodeIds.size > 0) {
          addChunkedIdRules(Array.from(bridgeNodeIds), "node", {
            "border-width": 5,
            "border-style": "solid",
            "border-color": "#f59e0b",
            "border-opacity": 1,
            "background-opacity": 1,
            "overlay-opacity": 0,
            "underlay-color": "#f59e0b",
            "underlay-opacity": 0.4,
            "underlay-padding": 8,
            "z-index": 9999,
          });
        }

        // Endpoint nodes: crisp solid cyan border + subtle glow
        const endpointIds = new Set();
        for (const id of pathNodeIds) {
          if (!bridgeNodeIds.has(id)) endpointIds.add(id);
        }
        if (endpointIds.size > 0) {
          addChunkedIdRules(Array.from(endpointIds), "node", {
            "border-width": 5,
            "border-style": "solid",
            "border-color": "#06b6d4",
            "border-opacity": 1,
            "background-opacity": 1,
            "overlay-opacity": 0,
            "underlay-color": "#06b6d4",
            "underlay-opacity": 0.4,
            "underlay-padding": 8,
            "z-index": 9999,
          });
        }

        // Active Find Bridges intermediate nodes: always highlight with a distinct violet
        // border + glow so clicking any bridge pill gives immediate visual confirmation
        // (even when the intermediate node is also on the crimson backbone).
        if (bridgeAddNodeIds.size > 0) {
          addChunkedIdRules(Array.from(bridgeAddNodeIds), "node", {
            "border-width": 5,
            "border-style": "solid",
            "border-color": "#7c3aed",
            "border-opacity": 1,
            "background-opacity": 1,
            "overlay-opacity": 0,
            "underlay-color": "#7c3aed",
            "underlay-opacity": 0.42,
            "underlay-padding": 9,
            "z-index": 9999,
          });
        }

        // Unpinned nodes just added by Find Paths / Find Bridges / Expand keep the
        // legend's "newly added" ring on the path view too; pinned nodes lose it.
        {
          const unpinned = Array.isArray(expandHistory)
            ? expandHistory.filter((h) => h && !h.pinned)
            : [];
          const lastBatch = unpinned.length ? unpinned[unpinned.length - 1] : null;
          const newOnPath = lastBatch ? (lastBatch.nodes || []).filter((id) => pathNodeIds.has(id)) : [];
          if (newOnPath.length > 0) {
            addChunkedIdRules(newOnPath, "node", NETMEDEX_NEW_NODE_RING);
          }
        }

        // Path edges: preserve each edge's Relationship Type color (green/red/blue/purple/orange/gray)
        // instead of painting every highlighted edge red, using thicker strokes + an underlay halo
        // (#fbbf24 amber for primary spotlight, #7c3aed violet for Find Bridges pills).
        const twohopSemanticEdgeIds = [];
        const twohopCooccurEdgeIds = [];
        const bridgeAddSemanticEdgeIds = [];
        const bridgeAddCooccurEdgeIds = [];
        const matchedVisiblePairs = new Set();
        const hiddenExistingPairs = new Set();
        for (const edge of edgeElements) {
          const data = edge.data || {};
          if (!data.id) continue;
          const pairKey = `${data.source}|${data.target}`;
          const revPairKey = `${data.target}|${data.source}`;
          const isMatched = pathEdgePairs.has(pairKey) || explicitEdgeIds.has(data.id);
          if (!isMatched) continue;
          if (relationHiddenEdgeIds.has(data.id)) {
            hiddenExistingPairs.add(pairKey);
            hiddenExistingPairs.add(revPairKey);
            continue;
          }
          matchedVisiblePairs.add(pairKey);
          matchedVisiblePairs.add(revPairKey);
          const isBridgeAdd = bridgeAddEdgePairs.has(pairKey) || bridgeAddExplicitEdgeIds.has(data.id);
          if (isBridgeAdd) {
            if (data.edge_type === "semantic") {
              bridgeAddSemanticEdgeIds.push(data.id);
            } else {
              bridgeAddCooccurEdgeIds.push(data.id);
            }
          } else if (data.edge_type === "semantic") {
            twohopSemanticEdgeIds.push(data.id);
          } else {
            twohopCooccurEdgeIds.push(data.id);
          }
        }
        const addSemanticPathEdgeGroup = (eids, { isDashed, isBridgeOverlay }) => {
          if (!eids || eids.length === 0) return;
          const byColor = new Map();
          for (const eid of eids) {
            const c = semanticEdgeColor(edgeDataById.get(eid));
            if (!byColor.has(c)) byColor.set(c, []);
            byColor.get(c).push(eid);
          }
          for (const [semColor, groupedIds] of byColor.entries()) {
            const edgeWidth = isDashed
              ? (isBridgeOverlay ? 4 : 3.5)
              : (isBridgeOverlay ? 7 : 6);
            const underlayOpacity = isDashed
              ? (isBridgeOverlay ? 0.14 : 0)
              : (isBridgeOverlay ? 0.34 : 0.24);
            const underlayPadding = isDashed
              ? (isBridgeOverlay ? 3 : 0)
              : (isBridgeOverlay ? 6 : 4);
            const style = {
              display: "element",
              events: "yes",
              "line-color": semColor,
              "target-arrow-color": semColor,
              "source-arrow-color": semColor,
              "underlay-color": isBridgeOverlay ? "#7c3aed" : "#fbbf24",
              "underlay-opacity": underlayOpacity,
              "underlay-padding": underlayPadding,
              "width": edgeWidth,
              "arrow-scale": isDashed ? 1.5 : 2.0,
              "opacity": 1,
              "line-opacity": isDashed ? 0.85 : 1,
              "min-zoomed-font-size": 0,
              "z-index": isBridgeOverlay ? 9999 : (isDashed ? 9997 : 9998),
              "label": "data(relation_display)",
              "font-size": 12,
              "font-weight": "bold",
              "text-background-opacity": 0.96,
              "text-background-color": "#ffffff",
              "text-background-padding": 3,
              "text-background-shape": "roundrectangle",
              "text-border-width": 1,
              "text-border-color": semColor,
              "text-border-opacity": 0.45,
              "color": semColor,
              "line-style": isDashed ? "dashed" : "solid",
            };
            if (isDashed) style["line-dash-pattern"] = [8, 8];
            addChunkedIdRules(groupedIds, "edge", style);
          }
        };
        addSemanticPathEdgeGroup(twohopSemanticEdgeIds, { isDashed: false, isBridgeOverlay: false });
        addSemanticPathEdgeGroup(twohopCooccurEdgeIds, { isDashed: true, isBridgeOverlay: false });
        addSemanticPathEdgeGroup(bridgeAddSemanticEdgeIds, { isDashed: false, isBridgeOverlay: true });
        addSemanticPathEdgeGroup(bridgeAddCooccurEdgeIds, { isDashed: true, isBridgeOverlay: true });
        const inferredGapSpecs = [];
        const seenGapIds = new Set();
        const isCjkUi = /[\u4e00-\u9fff]/.test(((document.getElementById("data-input") || {}).value) || "");
        for (const pair of chatOrderedPairs) {
          const pk = `${pair.source}|${pair.target}`;
          if (matchedVisiblePairs.has(pk)) continue;
          const gid = `__inferred_gap_${pair.source}_${pair.target}`;
          if (seenGapIds.has(gid)) continue;
          seenGapIds.add(gid);
          const isNonCausal = hiddenExistingPairs.has(pk);
          inferredGapSpecs.push({
            id: gid,
            source: pair.source,
            target: pair.target,
            label: isNonCausal
              ? (isCjkUi ? "關聯（非因果）" : "associated (non-causal)")
              : (isCjkUi ? "推測（無直接支持）" : "inferred (no direct PMID)"),
          });
        }
        if (inferredGapSpecs.length > 0) {
          addRule("edge[?is_inferred_gap]", {
            display: "element",
            events: "no",
            "curve-style": "bezier",
            "line-style": "dashed",
            "line-dash-pattern": [8, 6],
            "line-color": "#d97706",
            "target-arrow-shape": "triangle",
            "target-arrow-color": "#d97706",
            "arrow-scale": 1.8,
            width: 4,
            opacity: 0.92,
            "z-index": 9997,
            label: "data(inferred_label)",
            "font-size": 12,
            "font-weight": "bold",
            color: "#b45309",
            "text-background-opacity": 1,
            "text-background-color": "#fffbeb",
            "text-background-padding": 3,
            "text-background-shape": "roundrectangle",
            "text-border-width": 1,
            "text-border-color": "#f59e0b",
            "text-border-opacity": 0.75,
          });
        }
        syncInferredGapEdges(inferredGapSpecs);
        if (inferredGapSpecs.length > 0) {
          setTimeout(function () { syncInferredGapEdges(inferredGapSpecs); }, 150);
        }
        focusedPathNodes = new Set(pathNodeIds);
        focusedPathEdges = new Set([
          ...twohopSemanticEdgeIds, ...twohopCooccurEdgeIds,
          ...bridgeAddSemanticEdgeIds, ...bridgeAddCooccurEdgeIds,
        ]);

        // Smoothly animate & focus Cytoscape view on the highlighted topology
        // (in-place paths: only bring them into view if they are off screen)
        if (pathNodeIds.size > 0 && keepContext && pathChanged) {
          setTimeout(function () {
            try { netmedexEnsureVisible(netmedexChatGraph(), Array.from(pathNodeIds)); } catch (err) { }
          }, 120);
        } else if (pathNodeIds.size > 0 && pathChanged) {
          setTimeout(function () {
            try {
              const cyEl = document.getElementById('cy');
              if (cyEl && netmedexChatGraph()) {
                const selector = Array.from(pathNodeIds).map(function (nid) {
                  return 'node[id = "' + String(nid).replace(/"/g, '\\"') + '"]';
                }).join(', ');
                if (selector) {
                  const collection = netmedexChatGraph().$(selector);
                  if (collection && collection.length > 0) {
                    netmedexFocusCollection(netmedexChatGraph(), collection, 80);
                  }
                }
              }
            } catch (err) { }
          }, 120);
        }
      }
    }

    // 5) Subnetwork Isolation (Hide Unfocused Background) & Active Subnetwork State
    window._netmedexActiveSubnetworkRoots = activeRootIds;
    window._netmedexActivePaths = Array.isArray(twohopPaths) ? twohopPaths : [];
    const arrangeActive = window._netmedexArrange && window._netmedexArrange.mode === "arrange-toggle-btn";
    const wantsAutoLr = window._netmedexActivePaths.some((p) => p && p.auto_arrange_lr === true);
    if (wantsAutoLr || (arrangeActive && window._netmedexCurrentLayout === "pathway_lr")) {
      const backbone = netmedexPathBackbone(window._netmedexActivePaths);
      if (backbone.length) {
        if (wantsAutoLr && window._netmedexLastPathwayLrSig !== netmedexFlowKey(backbone)) {
          window._netmedexCurrentLayout = "pathway_lr";
        }
        netmedexQueuePathFlow(backbone);
      }
    }
    let activeFocusedNodes = (focusedPathNodes && focusedPathNodes.size > 0)
      ? focusedPathNodes
      : ((searchSubnetworkNodes && searchSubnetworkNodes.size > 0)
        ? searchSubnetworkNodes
        : (typeHighlightIds.size > 0 ? typeHighlightIds : null));
    let activeFocusedEdges = (focusedPathEdges && focusedPathEdges.size > 0)
      ? focusedPathEdges
      : ((searchSubnetworkEdges && searchSubnetworkEdges.size > 0) ? searchSubnetworkEdges : null);

    if (triggeredBySelectionOnly && activeFocusedNodes && activeFocusedNodes.size > 0) {
      // Do not overwrite an existing Path Finder or Highlight Nodes isolation
      // when the user clicks a node on the isolated path to view Node Info.
      return window.dash_clientside.no_update;
    }

    // Fallback: if Isolate is toggled ON with no search/path focus, isolate any
    // currently selected node(s) on the canvas along with their 1-hop neighborhood.
    if (isolateSubnetwork && (!activeFocusedNodes || activeFocusedNodes.size === 0)) {
      const cyInst = typeof netmedexChatGraph === "function" ? netmedexChatGraph() : null;
      const selectedIdSet = new Set();
      if (Array.isArray(selectedNodeData)) {
        for (const sd of selectedNodeData) {
          if (sd && sd.id && !sd.is_community) selectedIdSet.add(String(sd.id));
        }
      }
      if (cyInst) {
        cyInst.$("node:selected").forEach((n) => {
          if (!n.data("is_community")) selectedIdSet.add(String(n.id()));
        });
      }
      if (cyInst && selectedIdSet.size > 0) {
        const selFocusNodes = new Set();
        const selFocusEdges = new Set();
        selectedIdSet.forEach((sid) => {
          const n = cyInst.getElementById(sid);
          if (!n || !n.length || n.data("is_community")) return;
          selFocusNodes.add(sid);
          n.connectedEdges().forEach((e) => {
            const eid = String(e.id());
            if (!hideEdgeIds.has(eid)) {
              selFocusEdges.add(eid);
              selFocusNodes.add(String(e.source().id()));
              selFocusNodes.add(String(e.target().id()));
            }
          });
        });
        if (selFocusNodes.size > 0) {
          activeFocusedNodes = selFocusNodes;
          activeFocusedEdges = selFocusEdges;
        }
      }
    }

    const isolateStatusEl = document.getElementById("isolate-subnetwork-status");

    window._netmedexFocusedNodeIds = activeFocusedNodes ? Array.from(activeFocusedNodes) : [];
    window._netmedexFocusedEdgeIds = activeFocusedEdges ? Array.from(activeFocusedEdges) : [];

    if (isolateSubnetwork && activeFocusedNodes && activeFocusedNodes.size > 0) {
      const isolateHideNodes = [];
      const isolateHideEdges = [];
      const visibleParentIds = new Set();
      let totalRealNodes = 0;
      let hiddenRealNodesCount = 0;

      for (const node of nodeElements) {
        const d = node.data || {};
        if (!d.id || d.is_community) continue;
        const alreadyHidden = hideNodeIds.has(d.id);
        if (!alreadyHidden) totalRealNodes++;
        if (activeFocusedNodes.has(d.id)) {
          if (d.parent) visibleParentIds.add(d.parent);
        } else {
          isolateHideNodes.push(d.id);
          if (!alreadyHidden) hiddenRealNodesCount++;
        }
      }
      for (const node of nodeElements) {
        const d = node.data || {};
        if (d.id && d.is_community && !visibleParentIds.has(d.id)) {
          isolateHideNodes.push(d.id);
        }
      }
      for (const edge of edgeElements) {
        const d = edge.data || {};
        if (!d.id) continue;
        const keepEdge = activeFocusedEdges
          ? activeFocusedEdges.has(d.id)
          : (activeFocusedNodes.has(d.source) && activeFocusedNodes.has(d.target));
        if (!keepEdge) {
          isolateHideEdges.push(d.id);
        }
      }
      addChunkedIdRules(isolateHideNodes, "node", { display: "none" });
      addChunkedIdRules(isolateHideEdges, "edge", { display: "none" });

      if (isolateStatusEl) {
        const shownRealNodes = Math.max(0, totalRealNodes - hiddenRealNodesCount);
        isolateStatusEl.className = "small text-success fw-semibold mb-1";
        isolateStatusEl.textContent = `🔒 Isolated: showing ${shownRealNodes} of ${totalRealNodes} nodes (${hiddenRealNodesCount} hidden)`;
      }

      // Re-arrange once per focus set if the user has not already arranged
      // (Arrange / Pathway Flow); if already arranged, frame the isolated nodes smoothly.
      const userArranged = Boolean(window._netmedexArrange && window._netmedexArrange.mode === "arrange-toggle-btn");
      const isolateKey = Array.from(activeFocusedNodes).sort().join("|");
      if (!userArranged && window._netmedexIsolateKey !== isolateKey) {
        window._netmedexIsolateKey = isolateKey;
        setTimeout(function () {
          try {
            if (typeof netmedexArrange === "function") netmedexArrange("isolate");
          } catch (e) { }
        }, 140);
      } else if (userArranged && window._netmedexIsolateKey !== isolateKey) {
        window._netmedexIsolateKey = isolateKey;
        setTimeout(function () {
          try {
            const cyInst = netmedexChatGraph();
            if (cyInst) {
              const isoCol = cyInst.nodes().filter((n) => !n.isParent() && activeFocusedNodes.has(String(n.id())));
              if (isoCol.length > 0) netmedexFocusCollection(cyInst, isoCol, 65, 1.45);
            }
          } catch (e) { }
        }, 120);
      }
    } else {
      if (isolateStatusEl) {
        if (isolateSubnetwork && (!activeFocusedNodes || activeFocusedNodes.size === 0)) {
          isolateStatusEl.className = "small text-warning mb-1";
          isolateStatusEl.textContent = "ℹ️ Search nodes, run a Path Search, or click a node on the canvas to isolate.";
        } else {
          isolateStatusEl.className = "small text-warning mb-1";
          isolateStatusEl.textContent = "";
        }
      }
      if (window._netmedexIsolateKey) {
        window._netmedexIsolateKey = null;
        setTimeout(function () {
          try {
            if (window._netmedexArrange && window._netmedexArrange.mode === "isolate" && typeof netmedexEndAutoArrange === "function") {
              netmedexEndAutoArrange("isolate");
            } else {
              const cyInst = netmedexChatGraph();
              if (cyInst) netmedexFocusCollection(cyInst, cyInst.nodes(":visible"), 60, 1.45);
            }
          } catch (e) { }
        }, 60);
      }
    }

    // 5b) Visual encoding: Color & scale edges by publication recency & citation impact.
    // Applied AFTER search/path spotlights so toggling this switch always takes visible effect.
    if (colorByRecency) {
      let minYr = Infinity;
      let maxYr = -Infinity;
      for (const edge of edgeElements) {
        const yr = Number((edge.data || {}).max_year || 0);
        if (yr > 0) {
          if (yr < minYr) minYr = yr;
          if (yr > maxYr) maxYr = yr;
        }
      }
      const yrSpan = Math.max(1, maxYr - minYr);
      for (const edge of edgeElements) {
        const data = edge.data || {};
        if (!data.id || hideEdgeIds.has(data.id)) continue;
        const yr = Number(data.max_year || 0);
        const impact = Number(data.citation_impact || 1.0);
        const scaledWidth = Math.max(2.5, Math.min(9.0, 2.0 + impact * 2.4));
        // Older = cool blue (#2563eb) -> Mid = amber (#f59e0b) -> Recent = vibrant coral red (#dc2626)
        let color = "#94a3b8";
        if (yr > 0 && Number.isFinite(minYr)) {
          const norm = (yr - minYr) / yrSpan;
          if (norm >= 0.72) color = "#dc2626";
          else if (norm >= 0.42) color = "#f59e0b";
          else color = "#2563eb";
        }
        addRule(`edge[id="${data.id}"]`, {
          "line-color": color,
          "target-arrow-color": color,
          "source-arrow-color": color,
          "width": Number(scaledWidth.toFixed(1)),
        });
      }
    }

    const hasExpansion = (elements || []).some(el => el.data && el.data.expansion);
    const legendExp = document.getElementById("legend-expansion");
    if (legendExp) legendExp.classList.toggle("show", hasExpansion);
    if (hasExpansion) {
      addRule('node[expansion = "new"]', NETMEDEX_NEW_NODE_RING);
      addRule('node[expansion = "shared"]', {"border-color":"#2563eb","border-width":4});
      for (const [state, color] of [["new","#059669"], ["extended","#d97706"], ["conflict","#dc2626"]]) {
        addRule('edge[expansion = "' + state + '"]', {
          "line-color":color, "target-arrow-color":color, "source-arrow-color":color,
          ...(state === "conflict" ? {"line-style":"dashed"} : {})
        });
      }
      if (changesOnly === true) {
        addRule('node[expansion_changed = 0]', {display:"none"});
        addRule('edge[expansion = "original"]', {display:"none"});
      }
    }

    // Filters, highlights and graph rebuilds all pass through here; tell Chat
    // what is on screen once the new stylesheet has been applied.
    if (typeof window.netmedexPublishVisibleSubnetwork === "function") {
      window.netmedexPublishVisibleSubnetwork();
    }
    if (typeof window.netmedexDecorateChatEntityPills === "function") {
      setTimeout(window.netmedexDecorateChatEntityPills, 120);
    }

    return new_stylesheet.map(rule => {
      const { _netmedex_dynamic, ...cleanRule } = rule;
      return cleanRule;
    });
  },
  evidence_filter_status: function (threshold, elements) {
    // Live "showing N of M" line under the evidence-strength slider.
    const edges = (elements || []).filter((el) => el && el.data && el.data.source && el.data.edge_type !== "community");
    if (!edges.length) return "No edges in this graph.";
    const t = Number(threshold) || 0;
    const hidden = new Set(netmedexWeakestEdges(elements, t));
    const kept = edges.filter((el) => !hidden.has(el.data.id));
    const semantic = kept.filter((el) => el.data.edge_type === "semantic");
    const multi = semantic.filter((el) => (el.data.evidence_support || 0) >= 2).length;
    const pct = Math.round(t * 100);
    const head = t > 0
      ? `Showing ${kept.length} of ${edges.length} edges (weakest ${pct}% hidden)`
      : `Showing all ${edges.length} edges`;
    return semantic.length ? `${head} · ${multi} supported by ≥2 papers` : head;
  },

  sync_year_range_slider: function (elements) {
    let minYr = Infinity;
    let maxYr = -Infinity;
    for (const el of (elements || [])) {
      const d = (el && el.data) || {};
      if (!d.source || !d.target) continue;
      const yMin = Number(d.min_year || d.max_year || 0);
      const yMax = Number(d.max_year || d.min_year || 0);
      if (yMin > 0 && yMin < minYr) minYr = yMin;
      if (yMax > 0 && yMax > maxYr) maxYr = yMax;
    }
    if (!Number.isFinite(minYr) || !Number.isFinite(maxYr)) {
      const cur = new Date().getFullYear();
      return [cur - 10, cur, [cur - 10, cur], { [cur - 10]: String(cur - 10), [cur]: String(cur) }, true];
    }
    if (minYr === maxYr) {
      return [minYr - 1, maxYr, [minYr - 1, maxYr], { [minYr - 1]: String(minYr - 1), [maxYr]: String(maxYr) }, true];
    }
    const mid = Math.round((minYr + maxYr) / 2);
    const marks = { [minYr]: String(minYr), [maxYr]: String(maxYr) };
    if (mid > minYr && mid < maxYr) marks[mid] = String(mid);
    return [minYr, maxYr, [minYr, maxYr], marks, false];
  },

  filter_edges_by_confidence: function (threshold, elements, current_stylesheet) {
    return window.dash_clientside.clientside.apply_graph_visual_filters(
      threshold,
      "",
      [],
      elements,
      [],
      [
        "activates", "promotes", "inhibits", "suppresses",
        "regulates", "treats", "causes", "associated_with",
        "interacts_with", "co_mention", "semantic", "node", "community"
      ],
      ["show_edge_labels"],
      current_stylesheet
    );
  },
  update_edge_relationship_options: function (elements, currentValue, currentOptions) {
    if (!elements || !Array.isArray(elements) || elements.length === 0) {
      return [window.dash_clientside.no_update, window.dash_clientside.no_update];
    }
    const relCounts = {};
    for (const el of elements) {
      const data = el.data || {};
      if (data.source && data.target) {
        let rel = String(data.primary_relation || data.relation_display || "").toLowerCase().trim().replace(/[\s-]+/g, "_");
        let et = String(data.edge_type || data.type || "").toLowerCase().trim();
        if (!rel || rel === "unknown" || rel === "n/a") {
          rel = et === "community" ? "community" : "co_mention";
        }
        relCounts[rel] = (relCounts[rel] || 0) + 1;
      }
    }
    const keys = Object.keys(relCounts);
    if (keys.length === 0) {
      return [window.dash_clientside.no_update, window.dash_clientside.no_update];
    }
    // Sort by count descending
    keys.sort((a, b) => relCounts[b] - relCounts[a]);

    const labelMap = {
      activates: "activates (激活)",
      promotes: "promotes (促進)",
      inhibits: "inhibits (抑制)",
      suppresses: "suppresses (阻斷)",
      regulates: "regulates (調控)",
      treats: "treats (治療)",
      causes: "causes (致病/病理)",
      associated_with: "associated with (關聯)",
      interacts_with: "interacts with (互作)",
      co_mention: "co-mention (文獻共現)",
      community: "community (社群群聚)",
      upregulates: "upregulates (上調)",
      downregulates: "downregulates (下調)",
      blocks: "blocks (阻斷)",
      prevents: "prevents (預防)",
      induces: "induces (誘導)",
      stimulates: "stimulates (刺激)",
      modifies: "modifies (修飾)",
      targets: "targets (靶向)",
      binds_to: "binds to (結合)"
    };

    const options = keys.map((rel) => ({
      label: `${labelMap[rel] || rel} (${relCounts[rel]})`,
      value: rel
    }));
    // Keep the user's filter when the graph grows (expand / connect): a
    // relation they unchecked stays unchecked; relations new to the graph
    // start checked.
    const unchecked = new Set();
    if (Array.isArray(currentOptions) && Array.isArray(currentValue)) {
      const selected = new Set(currentValue);
      for (const o of currentOptions) {
        if (o && o.value !== undefined && !selected.has(o.value)) unchecked.add(o.value);
      }
    }
    const values = keys.filter((rel) => !unchecked.has(rel));
    return [options, values];
  },
  handle_graph_layout_change: function (layoutName, repulsion) {
    if (!layoutName) return window.dash_clientside.no_update;
    window._netmedexCurrentLayout = layoutName;
    const cy = netmedexChatGraph();
    if (!cy) return window.dash_clientside.no_update;
    setTimeout(function () {
      const highlighted = (typeof netmedexGetHighlightedElements === "function") ? netmedexGetHighlightedElements() : null;
      const activePaths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
      const hasAutoLr = activePaths.some((p) => p && p.auto_arrange_lr === true);
      // Choosing a layout re-arranges while Arrange is on; Pathway Flow (A -> ... -> B)
      // also applies when user manually switches to it, unless Find Paths is waiting for the nodes to mount.
      if (layoutName === "pathway_lr" && window._netmedexAutoLrTimer) return;
      if (window._netmedexArrange && window._netmedexArrange.mode === "arrange-toggle-btn") {
        netmedexArrange("arrange-toggle-btn", layoutName, repulsion);
      } else if (layoutName === "pathway_lr" && !hasAutoLr && (activePaths.length > 0 || (highlighted && highlighted.length > 0))) {
        const backbonePaths = netmedexPathBackbone(activePaths);
        const pathSig = netmedexFlowKey(backbonePaths);
        if (!pathSig || window._netmedexLastPathwayLrSig !== pathSig) {
          if (pathSig) window._netmedexLastPathwayLrSig = pathSig;
          netmedexArrange("arrange-toggle-btn", "pathway_lr", repulsion);
        }
      }
    }, 180);
    return window.dash_clientside.no_update;
  }
};

// --- GLOBAL PURE-JS INTERACTION HANDLERS ---
// This handles the copy feature using event delegation on the document.
// This is 100% stable regardless of Dash re-renders or component replacement.
document.addEventListener("click", function (e) {
  const syncBtn = e.target.closest(".js-sync-chat-entities-btn");
  if (syncBtn) {
    e.preventDefault();
    let names = [];
    try { names = JSON.parse(syncBtn.getAttribute("data-sync-entities") || "[]"); } catch (err) { names = []; }
    if (names.length && typeof window.netmedexRequestPath === "function") {
      window.netmedexRequestPath({ names: names, merge: true, no_spotlight: true, entity_sync: true }, syncBtn);
    }
    return;
  }

  const addNodeBtn = e.target.closest(".js-add-search-node-btn");
  if (addNodeBtn) {
    e.preventDefault();
    const nm = addNodeBtn.getAttribute("data-node-name") || "";
    const rawId = addNodeBtn.getAttribute("data-raw-id") || "";
    if ((!nm && !rawId) || typeof window.netmedexRequestPath !== "function") return;
    const payload = rawId
      ? { raw_paths: [[rawId]], merge: true, no_spotlight: true }
      : { names: [nm], merge: true, no_spotlight: true };
    const dash = window.dash_clientside;
    if (dash && typeof dash.set_props === "function") {
      // Clear Search Nodes input & hint banner so the filter does not dim the
      // rest of the original graph right after the new node is added.
      dash.set_props("graph-node-search", { value: "" });
      dash.set_props("search-full-graph-hint", { children: "" });
    }
    window.netmedexRequestPath(payload, addNodeBtn);
    return;
  }

  const wlBtn = e.target.closest(".js-weakest-link-btn");
  if (wlBtn) {
    e.preventDefault();
    const q = wlBtn.getAttribute("data-followup-query") || "";
    if (!q) return;
    const dash = window.dash_clientside;
    if (dash && typeof dash.set_props === "function") {
      // Write first so the input-type callback receives the question as State.
      dash.set_props("data-input", { value: q });
      dash.set_props("api-toggle-items", { value: "api" });
      dash.set_props("input-type-selection", { value: "query" });
      dash.set_props("ai-search-toggle", { value: true });
      const graph = netmedexChatGraph();
      const positions = Object.create(null);
      if (graph && graph.nodes) {
        graph.nodes(":visible").forEach(node => {
          const id = node.data("raw_node_id");
          const pos = node.position();
          if (id && pos) positions[id] = [pos.x, pos.y];
        });
      }
      dash.set_props("supplement-request", {data: {question:q, origin:wlBtn.dataset.followupOrigin, positions, nonce:Date.now()}});
      dash.set_props("sidebar-panel-toggle", { active_tab: "search" });
    }
    const assistant = document.getElementById("chat-modal");
    if (assistant && !assistant.classList.contains("is-minimized") &&
        (assistant.classList.contains("is-maximized") || window.innerWidth < 980)) {
      document.getElementById("floating-chat-minimize-btn")?.click();
    }
    const sidebar = document.getElementById("sidebar-container");
    if (sidebar && sidebar.classList.contains("sidebar-collapsed")) {
      const toggleBtn = document.getElementById("sidebar-toggle-btn");
      if (toggleBtn) toggleBtn.click();
    }
    setTimeout(function () {
      const inp = document.getElementById("data-input");
      if (inp) {
        inp.focus();
        inp.style.transition = "box-shadow 0.25s ease";
        inp.style.boxShadow = "0 0 0 3px rgba(13, 110, 253, 0.45)";
        setTimeout(function () { inp.style.boxShadow = ""; }, 1800);
      }
    }, 150);
    return;
  }

  const btn = e.target.closest(".js-copy-btn");
  if (!btn) return;

  const copyId = btn.getAttribute("data-copy-id");
  const textEl = document.getElementById("copy-text-" + copyId);
  if (!textEl) return;

  const textToCopy = textEl.textContent;

  // Copy to clipboard
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(textToCopy);
  } else {
    const textArea = document.createElement("textarea");
    textArea.value = textToCopy;
    textArea.style.position = "fixed";
    textArea.style.left = "-9999px";
    textArea.style.top = "-9999px";
    document.body.appendChild(textArea);
    textArea.focus();
    textArea.select();
    document.execCommand("copy");
    textArea.remove();
  }

  // Visual Feedback (Toggle class)
  btn.classList.remove("bi-files", "text-secondary");
  btn.classList.add("bi-check2", "text-success");

  setTimeout(function () {
    // Revert back if the button is still in the DOM
    if (btn && btn.classList.contains("bi-check2")) {
      btn.classList.remove("bi-check2", "text-success");
      btn.classList.add("bi-files", "text-secondary");
    }
  }, 2000);
});

// Prevent accidental reload from empty, fragment, or pseudo-reference links in chat markdown
document.addEventListener("click", function (e) {
  const link = e.target.closest("#chat-messages a");
  if (!link) return;
  const href = link.getAttribute("href");
  if (!href || href === "#" || href.trim() === "" || href.startsWith("javascript:")) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }
  // Allow real external links (PubMed, HTTPS/HTTP URLs) but prevent relative path navigations that reload the app
  if (!href.startsWith("http://") && !href.startsWith("https://") && !href.startsWith("mailto:")) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }
});

// Chat Send Button & Suggested Questions Processing Feedback
document.addEventListener("click", function (e) {
  const btn = e.target.closest(".suggested-question-btn, #chat-send-btn");
  if (!btn) return;

  // Handle suggested question pills: immediate visual feedback and debounce/disable
  if (btn.classList.contains("suggested-question-btn")) {
    if (btn.dataset.clicked === "true") {
      e.preventDefault();
      e.stopPropagation();
      return false;
    }
    btn.dataset.clicked = "true";

    // Disable all suggestion buttons in this group to avoid race conditions
    const parentContainer = btn.closest(".message-suggestions") || btn.parentElement;
    if (parentContainer) {
      const allPills = parentContainer.querySelectorAll(".suggested-question-btn");
      allPills.forEach((p) => {
        p.style.pointerEvents = "none";
        p.style.opacity = p === btn ? "1.0" : "0.5";
      });
    }

    // Add inline micro-spinner to the clicked button
    if (!btn.querySelector(".spinner-border")) {
      const spinner = document.createElement("span");
      spinner.className = "spinner-border spinner-border-sm me-1";
      spinner.setAttribute("role", "status");
      spinner.setAttribute("aria-hidden", "true");
      btn.prepend(spinner);
    }
  }

  btn.classList.add("processing");

});

// This is the only writer for path-button toggles. No server callback races it.
document.addEventListener("click", function (event) {
  const button = event.target.closest(".path-focus-btn");
  if (!button) return;
  const isBridgeBtn = Boolean(
    button.closest("#edge-bridge-status") || button.getAttribute("data-bridge-addition") === "true"
  );
  const isChatPathBtn = Boolean(button.closest("#chat-messages"));
  const pathKey = (p) => ((p && (p.path || p.names)) || []).map(String).join(">");
  const wasActive = button.classList.contains("active");

  let parsed;
  try {
    parsed = JSON.parse(button.dataset.pathJson || "{}");
  } catch (error) { parsed = null; }
  const pathsArray = Array.isArray(parsed) ? parsed : (parsed ? [parsed] : []);
  let validPaths = pathsArray.filter(
    (p) => p && (Array.isArray(p.path) || Array.isArray(p.names))
  );

  const isPathFinder = Boolean(button.closest("#path-search-status"));
  const pathGroupContainer = button.closest("#path-search-status, #connect-node-status");
  const isAllBtn = button.getAttribute("data-all-paths") === "true" || pathsArray.length > 1;

  if (pathGroupContainer && !isBridgeBtn) {
    const allBtn = pathGroupContainer.querySelector('.path-focus-btn[data-all-paths="true"]');
    const indivBtns = Array.from(pathGroupContainer.querySelectorAll('.path-focus-btn:not([data-all-paths="true"])'));
    const cyNow = netmedexChatGraph();
    const dash = window.dash_clientside;

    const emitGroupPaths = (rawList, activeJsonToken) => {
      const seen = new Set();
      const nextPaths = [];
      for (const item of rawList) {
        if (!item || !(Array.isArray(item.path) || Array.isArray(item.names))) continue;
        const k = pathKey(item);
        if (k && seen.has(k)) continue;
        if (k) seen.add(k);
        nextPaths.push(Object.assign({}, item, {
          keep_context: false,
          auto_arrange_lr: isPathFinder,
        }));
      }
      if (!nextPaths.length) return;
      window._netmedexActivePathJson = activeJsonToken || null;
      document.querySelectorAll(".chat-path-line.active, .entity-focus-btn.active, .chat-entity-chip.active, .chat-view-snapshot-card.active")
        .forEach((el) => el.classList.remove("active"));
      if (dash && typeof dash.set_props === "function") {
        dash.set_props("twohop-highlight-paths", { data: nextPaths });
      }
    };

    if (isAllBtn) {
      if (wasActive && !isPathFinder) {
        netmedexClearPathFocus();
        return;
      }
      if (wasActive && isPathFinder && cyNow) {
        // Already showing every path: re-sending the same paths changes nothing on the
        // canvas, so zoom to them instead so the click has a visible result.
        let ids = [];
        try {
          const p = JSON.parse((allBtn || button).dataset.pathJson || "[]");
          ids = (Array.isArray(p) ? p : [p]).flatMap((x) => (x && Array.isArray(x.path) ? x.path : []));
        } catch (err) { }
        const focus = cyNow.collection(ids.map((id) => cyNow.getElementById(String(id))).filter((n) => n && n.length));
        if (focus.length) cyNow.animate({ fit: { eles: focus, padding: 70 } }, { duration: 350 });
        return;
      }
      indivBtns.forEach((b) => {
        b.classList.remove("active");
        b.setAttribute("aria-pressed", "false");
      });
      if (allBtn) {
        allBtn.classList.add("active");
        allBtn.setAttribute("aria-pressed", "true");
        let allParsed = validPaths;
        try {
          const p = JSON.parse(allBtn.dataset.pathJson || "[]");
          if (Array.isArray(p)) allParsed = p;
        } catch (err) { }
        emitGroupPaths(allParsed, allBtn.dataset.pathJson);
      } else {
        button.classList.add("active");
        button.setAttribute("aria-pressed", "true");
        emitGroupPaths(validPaths, button.dataset.pathJson);
      }
      return;
    }

    // Individual pill inside Path Finder or Connect to Core Nodes:
    // supports multi-selecting multiple pills & clean deselection back to All (N) Paths.
    const nextOn = !wasActive;
    button.classList.toggle("active", nextOn);
    button.setAttribute("aria-pressed", nextOn ? "true" : "false");

    const activeIndiv = indivBtns.filter((b) => b.classList.contains("active"));
    if (activeIndiv.length > 0) {
      if (allBtn) {
        allBtn.classList.remove("active");
        allBtn.setAttribute("aria-pressed", "false");
      }
      const combined = [];
      for (const b of activeIndiv) {
        try {
          const p = JSON.parse(b.dataset.pathJson || "{}");
          const arr = Array.isArray(p) ? p : (p ? [p] : []);
          for (const item of arr) {
            if (item && (Array.isArray(item.path) || Array.isArray(item.names))) combined.push(item);
          }
        } catch (err) { }
      }
      const rawPaths = combined.filter((p) => Array.isArray(p.raw)).map((p) => p.raw.map(String));
      if (rawPaths.length && cyNow && typeof window.netmedexRequestPath === "function") {
        const present = new Set(cyNow.nodes().map((n) => String(n.data("raw_node_id"))));
        if (rawPaths.some((p) => p.some((r) => !present.has(r)))) {
          window.netmedexRequestPath({ raw_paths: rawPaths, merge: false }, button);
          return;
        }
      }
      emitGroupPaths(combined, activeIndiv.length === 1 ? activeIndiv[0].dataset.pathJson : "__multi__");
      return;
    }

    // All individual pills were deselected -> restore "All (N) Paths" (keep Path Finder A->B intact)
    if (allBtn) {
      allBtn.classList.add("active");
      allBtn.setAttribute("aria-pressed", "true");
      let allParsed = [];
      try {
        const p = JSON.parse(allBtn.dataset.pathJson || "[]");
        if (Array.isArray(p)) allParsed = p;
      } catch (err) { }
      if (allParsed.length > 0) {
        emitGroupPaths(allParsed, allBtn.dataset.pathJson);
        return;
      }
    }
    if (isPathFinder) {
      // Single-result Path Finder with no All button: keep it highlighted unless Clear is pressed.
      button.classList.add("active");
      button.setAttribute("aria-pressed", "true");
      return;
    }
    netmedexClearPathFocus();
    return;
  }

  if (wasActive) {
    if (isBridgeBtn) {
      // Toggle OFF only this bridge overlay while keeping the existing pathway intact.
      button.classList.remove("active");
      button.setAttribute("aria-pressed", "false");
      const removeKeys = new Set(validPaths.map(pathKey));
      const existing = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
      const remaining = existing.filter((p) => !removeKeys.has(pathKey(p)));
      const dash = window.dash_clientside;
      if (dash && typeof dash.set_props === "function") {
        dash.set_props("twohop-highlight-paths", { data: remaining });
      }
      return;
    }
    netmedexClearPathFocus();
    return;
  }
  if (validPaths.length === 0) return;

  const existing = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
  const hasExisting = existing.length > 0;
  // Dim unrelated background (keep_context: false) for all path-focus pills
  // (Directional Path Search, Connect to Core Nodes, Chat path pills) so the
  // clicked pathway stands out cleanly instead of unhiding 60+ background nodes.
  // Only Find Bridges pills inherit the existing dimming mode (or keep context
  // when no prior pathway spotlight is active).
  const inPlace = true;
  const inheritKeepContext = isBridgeBtn
    ? (hasExisting ? existing.every((p) => p && p.keep_context) : true)
    : false;
  validPaths = validPaths.map((p) => Object.assign({}, p, {
    keep_context: inheritKeepContext,
    auto_arrange_lr: false,
    ...(isBridgeBtn ? { is_bridge_addition: true, source: "edge_bridge" } : {}),
    ...(isChatPathBtn && !isBridgeBtn ? { source: "chat_text" } : {}),
  }));

  // Find Bridges pills carry graph ids: a path with nodes not on the canvas is
  // added next to its neighbours (no re-layout) and then highlighted.
  const rawPaths = validPaths.filter((p) => Array.isArray(p.raw)).map((p) => p.raw.map(String));
  const cyNow = netmedexChatGraph();
  if (isChatPathBtn && !isBridgeBtn && typeof window.netmedexSnapshotPreChatFocus === "function") {
    window.netmedexSnapshotPreChatFocus(cyNow);
  }
  if (rawPaths.length && cyNow && typeof window.netmedexRequestPath === "function") {
    const present = new Set(cyNow.nodes().map((n) => String(n.data("raw_node_id"))));
    if (rawPaths.some((p) => p.some((r) => !present.has(r)))) {
      window.netmedexRequestPath({ raw_paths: rawPaths, merge: isBridgeBtn }, button);
      return;
    }
  } else if (cyNow && typeof window.netmedexRequestPath === "function") {
    // Chat paths name their entities: add the ones not on the canvas first.
    const missing = validPaths.some((p) => (p.names || []).some((nm) => !netmedexFindByName(cyNow, nm).length));
    const names = validPaths.length === 1 ? (validPaths[0].names || []) : [];
    if (missing && names.length) {
      window.netmedexRequestPath({ names: names.map(String) }, button);
      return;
    }
  }

  let nextPaths = validPaths;
  if (isBridgeBtn && hasExisting) {
    // Additive merge: append newly clicked bridge(s) onto the existing highlighted paths.
    const seen = new Set(existing.map(pathKey));
    nextPaths = existing.slice();
    for (const p of validPaths) {
      const k = pathKey(p);
      if (k && !seen.has(k)) {
        seen.add(k);
        nextPaths.push(p);
      }
    }
    button.classList.add("active");
    button.setAttribute("aria-pressed", "true");
  } else {
    // Remembered so the pills rebuilt by apply_graph_visual_filters (which runs
    // again as soon as twohop-highlight-paths changes) keep this one active.
    window._netmedexActivePathJson = button.dataset.pathJson;
    document.querySelectorAll(".chat-path-line.active, .entity-focus-btn.active, .chat-entity-chip.active, .chat-view-snapshot-card.active")
      .forEach((el) => el.classList.remove("active"));
    document.querySelectorAll(".path-focus-btn").forEach((other) => {
      const same = other.dataset.pathJson === button.dataset.pathJson;
      other.classList.toggle("active", same);
      other.setAttribute("aria-pressed", same ? "true" : "false");
    });
  }
  const dash = window.dash_clientside;
  if (dash && typeof dash.set_props === "function") {
    dash.set_props("twohop-highlight-paths", { data: nextPaths });
    // In floating window mode, do NOT close the window so the user can see both chat and the focused path simultaneously!
  }
  if (inPlace) return;  // apply_graph_visual_filters keeps the path in view
  const focus = function () {
    const cy = netmedexBindPathReset();
    if (!cy) return;
    cy.resize();
    const ids = new Set();
    const names = new Set();
    for (const p of validPaths) {
      for (const id of (p.path || [])) ids.add(String(id));
      for (const n of (p.names || [])) names.add(String(n).toLowerCase().trim());
    }
    // Collection filtering safely supports quotes and punctuation in node IDs.
    const targets = cy.nodes().filter((node) => {
      const d = node.data();
      return (
        ids.has(String(node.id())) ||
        [d.name, d.label, d.id].some(
          (value) => value != null && names.has(String(value).toLowerCase().trim())
        )
      );
    });
    netmedexFocusCollection(cy, targets, 70);
  };
  setTimeout(focus, 50);
});

// Clear explicit path spotlight when the user manually types into #graph-node-search
document.addEventListener("input", function (event) {
  if (event.target && event.target.id === "graph-node-search") {
    netmedexClearPathFocus();
  }
});

// Entity button in Chat: highlight the entity on the network as it is; if it is
// not on the canvas yet, add it next to its neighbours first (like a path).
function netmedexFindByName(cy, entityName) {
  const q = String(entityName || "").toLowerCase().trim();
  if (!cy || !q) return cy ? cy.collection() : null;
  const SYNONYM_MAP = {
    "阿茲海默症": ["alzheimer's disease", "alzheimer"],
    "阿茲海默": ["alzheimer's disease", "alzheimer"],
    "阿爾茨海默病": ["alzheimer's disease", "alzheimer"],
    "神經炎症": ["neuroinflammation"],
    "神經發炎": ["neuroinflammation"],
    "發炎": ["inflammation"],
    "炎症": ["inflammation"],
    "神經退化": ["neurodegeneration", "neurodegenerative diseases"],
    "神經退化性疾病": ["neurodegenerative diseases", "neurodegeneration"],
    "神經退行性病變": ["neurodegeneration", "neurodegenerative diseases"],
    "失智症": ["dementia", "alzheimer's disease"],
    "失智": ["dementia"],
    "自噬": ["autophagy"],
    "自噬作用": ["autophagy"],
    "氧化壓力": ["oxidative stress"],
    "細胞凋亡": ["apoptosis"],
    "認知功能障礙": ["cognitive impairment", "cognitive decline"],
    "認知衰退": ["cognitive decline", "cognitive impairment"],
    "神經保護": ["neuroprotection"],
    "薑黃素": ["curcumin"],
    "白藜蘆醇": ["resveratrol"],
    "人參皂苷": ["ginsenosides"],
    "石杉鹼甲": ["huperzine a"],
    "類澱粉蛋白": ["amyloid", "abeta"],
    "三甲胺氧化物": ["tmao"],
    "氧化三甲胺": ["tmao"],
    "膽鹼": ["choline"],
  };
  const normChoices = SYNONYM_MAP[q] || [q];
  return cy.nodes().filter(node => {
    if (node.isParent()) return false;
    const d = node.data() || {};
    const vals = [node.id(), d.name, d.label, d.standardized_id].map(v => String(v || "").toLowerCase().trim());
    const aliases = (d.aliases || []).map(a => String(a).toLowerCase());
    if (vals.includes(q) || aliases.includes(q)) return true;
    return normChoices.some((cand) => vals.includes(cand) || aliases.includes(cand));
  });
}

document.addEventListener("click", function (event) {
  const button = event.target.closest(".entity-focus-btn");
  if (button) netmedexFocusEntity(button);
});

// Shared by the entity buttons under a reply and the inline entity chips in its text.
function netmedexFocusEntity(button) {
  const entityName = button.getAttribute("data-entity");
  if (!entityName) return;
  if (button.classList.contains("active")) {
    netmedexClearPathFocus();
    return;
  }
  const cy = netmedexBindPathReset();
  if (!cy) return;
  const targets = netmedexFindByName(cy, entityName).filter(function (n) {
    return n.style("display") !== "none" && !n.hasClass("filtered-hidden");
  });
  if (!targets.length) {
    if (typeof window.netmedexRequestPath === "function") {
      window.netmedexRequestPath({ names: [entityName], merge: true, no_spotlight: true }, button);
    }
    return;
  }
  // Snapshot any existing non-chat pathway spotlight + camera before focusing a Chat entity
  // so clicking the entity pill again cleanly restores the user's prior view.
  if (!window._netmedexPreChatFocus) {
    const curPaths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
    const nonChatPaths = curPaths.filter((p) => p && p.source !== "chat_entity" && p.source !== "chat_text");
    window._netmedexPreChatFocus = {
      paths: nonChatPaths,
      zoom: cy.zoom(),
      pan: { x: cy.pan("x"), y: cy.pan("y") },
    };
  }
  document.querySelectorAll(".path-focus-btn.active, .entity-focus-btn.active, .chat-path-line.active, .chat-entity-chip.active")
    .forEach((b) => { b.classList.remove("active"); b.setAttribute("aria-pressed", "false"); });
  button.classList.add("active");
  const node = targets[0];
  window.dash_clientside.set_props("twohop-highlight-paths", {
    data: [{
      path: [node.id()], names: [node.data("name") || entityName], keep_context: false, source: "chat_entity",
    }]
  });
}

// Global initialization and cleanup
(function () {
  /**
   * Draggable Legend
   */
  function makeLegendDraggable() {
    const legend = document.getElementById('legend-container');
    if (!legend || legend._dragInitialised) return;
    legend._dragInitialised = true;

    let dragging = false;
    let activePointerId = null;
    let offsetX = 0;
    let offsetY = 0;

    function finishLegendDrag() {
      if (!dragging) return;
      dragging = false;
      if (activePointerId !== null) {
        try { legend.releasePointerCapture(activePointerId); } catch (err) {}
      }
      activePointerId = null;
      legend.style.cursor = 'grab';
    }

    legend.addEventListener('pointerdown', function (e) {
      // Capturing a button press on the legend redirects the Undo click.
      if (e.target.closest("button, a, input, select")) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      dragging = true;
      activePointerId = e.pointerId;
      try { legend.setPointerCapture(e.pointerId); } catch (err) {}
      legend.style.cursor = 'grabbing';

      const rect = legend.getBoundingClientRect();
      const parentRect = legend.offsetParent
        ? legend.offsetParent.getBoundingClientRect()
        : { top: 0, left: 0 };

      legend.style.position = 'absolute';
      legend.style.marginLeft = '0';
      legend.style.bottom = 'auto';
      legend.style.right = 'auto';
      legend.style.top = (rect.top - parentRect.top) + 'px';
      legend.style.left = (rect.left - parentRect.left) + 'px';

      offsetX = e.clientX - rect.left;
      offsetY = e.clientY - rect.top;

      e.preventDefault();
    });

    document.addEventListener('pointermove', function (e) {
      if (!dragging) return;
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      const parentRect = legend.offsetParent
        ? legend.offsetParent.getBoundingClientRect()
        : { top: 0, left: 0 };

      legend.style.left = (e.clientX - parentRect.left - offsetX) + 'px';
      legend.style.top = (e.clientY - parentRect.top - offsetY) + 'px';
    });

    document.addEventListener('pointerup', function (e) {
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      finishLegendDrag();
    });

    document.addEventListener('pointercancel', function (e) {
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      finishLegendDrag();
    });
  }

  /**
   * ChatGPT-like input behavior:
   * - Enter => send
   * - Shift+Enter => newline
   * - Disable send button for blank input
   * - Keep input focused after sending
   */
  function setupChatInputBehavior() {
    const pairs = [
      { inputId: 'chat-input-box', buttonId: 'chat-send-btn' },
    ];

    pairs.forEach(({ inputId, buttonId }) => {
      const input = document.getElementById(inputId);
      const button = document.getElementById(buttonId);
      if (!input || !button) return;
      const syncButtonState = () => {
        button.disabled = input.disabled || button.classList.contains("is-responding")
          || !(input.value || "").trim();
      };
      syncButtonState();
      if (input._chatBehaviorBound) return;
      input._chatBehaviorBound = true;
      new MutationObserver(syncButtonState).observe(button, {
        attributes: true, attributeFilter: ["class"]
      });

      const autoResize = () => {
        input.style.height = 'auto';
        const minHeight = 92; // ~3 lines including vertical padding
        const maxHeight = 220;
        const next = Math.min(input.scrollHeight, maxHeight);
        input.style.height = `${Math.max(next, minHeight)}px`;
        input.style.overflowY = input.scrollHeight > maxHeight ? 'auto' : 'hidden';
      };

      autoResize();

      input.addEventListener('input', () => {
        autoResize();
        syncButtonState();
      });

      input.addEventListener('keydown', (e) => {
        if (e.isComposing) return;
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          autoResize();
          syncButtonState();
          if (!button.disabled) {
            button.click();
            setTimeout(() => input.focus(), 50);
          }
        }
      });

      button.addEventListener('click', () => {
        setTimeout(autoResize, 0);
        setTimeout(() => input.focus(), 50);
      });
    });
  }

  /**
   * Handle outside clicks to close advanced settings
   */
  function handleAdvancedSettingsOutsideClick(event) {
    const aBtn = document.getElementById('advanced-settings-btn');
    const railBtn = document.getElementById('sidebar-rail-settings-btn');
    const aCollapse = document.getElementById('advanced-settings-collapse');

    // Check if the panel is currently displayed
    if (aBtn && aCollapse && aCollapse.style.display !== 'none') {
      if (!event.target || !document.contains(event.target)) return;

      // Ignore clicks on portal elements (like dropdown menus)
      const isPortalClick = event.target.closest('.Select-menu-outer') ||
        event.target.closest('.VirtualizedSelect__menu') ||
        event.target.closest('.rc-slider-tooltip') ||
        event.target.closest('.Select-option') ||
        event.target.closest('.VirtualizedSelectOption') ||
        event.target.closest('.dropdown-menu') ||
        event.target.closest('[class*="-menu"]');

      if (isPortalClick) return;

      // If click is outside panel and settings trigger buttons
      if (
        !aCollapse.contains(event.target) &&
        !aBtn.contains(event.target) &&
        !(railBtn && railBtn.contains(event.target))
      ) {
        const closeBtn = document.getElementById('close-advanced-settings-btn');
        if (closeBtn) {
          closeBtn.click();
        } else {
          aBtn.click();
        }
      }
    }
  }

  function setupGraphEmptyState() {
    const container = document.getElementById('cy-graph-container');
    const emptyState = document.getElementById('graph-empty-state');
    if (!container || !emptyState) return;
    if (container._emptyStateInitialized) return;
    container._emptyStateInitialized = true;

    function update() {
      const submitBtn = document.getElementById('submit-button');
      const isRunning = submitBtn && submitBtn.disabled;
      const isHidden = container.style.visibility !== 'visible';
      emptyState.style.display = (isHidden && !isRunning) ? 'flex' : 'none';

      if (!isHidden) {
        setTimeout(function () {
          window.dispatchEvent(new Event('resize'));
          const cyEl = document.getElementById('cy');
          if (cyEl && netmedexChatGraph()) {
            try {
              netmedexChatGraph().resize();
              netmedexChatGraph().fit(undefined, 60);
            } catch (e) { }
          }
        }, 150);
      }
    }

    update();
    const obs = new MutationObserver(update);
    obs.observe(container, { attributes: true, attributeFilter: ['style'] });
    const submitBtn = document.getElementById('submit-button');
    if (submitBtn) obs.observe(submitBtn, { attributes: true, attributeFilter: ['disabled'] });
  }

  function init() {
    setupChatInputBehavior();
    makeLegendDraggable();
    setupGraphEmptyState();
  }

  // Bind outside click listener once
  if (!window._netmedex_outside_click_bound) {
    document.addEventListener('click', handleAdvancedSettingsOutsideClick);
    window._netmedex_outside_click_bound = true;
  }

  // Initial call
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  // Throttled observer for dynamic elements
  let timeout = null;
  const bodyObserver = new MutationObserver(() => {
    if (timeout) return;
    timeout = setTimeout(() => {
      init();
      timeout = null;
    }, 500); // Only check twice per second max
  });
  bodyObserver.observe(document.body, { childList: true, subtree: true });
})();

// --- RELATIONSHIP CATEGORY TOGGLE & FINE-TUNE HANDLERS ---
// Inline notice next to a Causal Only button ("" removes it).
function netmedexShowCausalNotice(anchorBtn, message) {
  document.querySelectorAll(".causal-only-notice").forEach((el) => el.remove());
  if (!message || !anchorBtn) return;
  const note = document.createElement("div");
  note.className = "causal-only-notice small text-muted mt-1";
  note.setAttribute("role", "status");
  note.textContent = "⚠ " + message;
  (anchorBtn.parentElement || anchorBtn).insertAdjacentElement("afterend", note);
  setTimeout(() => note.remove(), 8000);
}

(function initRelCategoryHandlers() {
  const REL_CATEGORIES = {
    activation: ["activates", "promotes", "upregulates", "induces", "stimulates", "enhances", "increases", "triggers", "accelerates"],
    inhibition: ["inhibits", "suppresses", "downregulates", "blocks", "decreases", "attenuates", "reduces", "prevents", "reverses", "represses", "antagonizes"],
    regulation: ["regulates", "modifies", "targets", "expresses", "interacts_with", "affects", "controls", "mediates", "phosphorylates", "methylates", "acetylates", "ubiquitinates", "metabolizes", "synthesizes", "degrades", "catalyzes", "transcribes", "translates", "carries"],
    treatment: ["treats", "prevents", "cures", "ameliorates", "alleviates", "causes", "triggers", "leads_to", "results_in", "therapeutic", "relieves"],
    interaction: ["associated_with", "binds_to", "correlates_with", "co-occurs", "complex_with", "homolog_to", "interacts"],
    cooccurrence: ["co_mention", "co-mention", "cooccurrence", "node", "community", "semantic"],
    neutral: ["no_effect"]
  };
  // Every relation belongs to exactly one category, so each chip hides all of
  // its edges. Lists overlapped (prevents, triggers) and missed relations:
  // related_to and interacts_with stayed visible with Association off, and
  // phosphorylates, carries, metabolizes ... had no chip at all. Symmetric
  // relations (netmedex/relation_types.py) are associations, as in Causal Only;
  // any other directional relation counts as regulation.
  const SYMMETRIC = new Set(["interacts_with", "associated_with", "co_occurs_with", "correlates_with",
    "binds_to", "complexes_with", "complex_with", "related_to", "co_occurs", "correlated_with",
    "homolog_to", "interacts"]);
  const ORDER = ["neutral", "cooccurrence", "inhibition", "activation", "treatment", "interaction", "regulation"];
  const norm = (r) => String(r).toLowerCase().trim().replace(/[\s-]+/g, "_");
  const CATEGORY_OF = new Map();
  for (const cat of ORDER) {
    for (const r of REL_CATEGORIES[cat]) if (!CATEGORY_OF.has(norm(r))) CATEGORY_OF.set(norm(r), cat);
  }
  function categoryOf(rel) {
    const r = norm(rel);
    if (r === "no_effect") return "neutral";
    if (SYMMETRIC.has(r)) return "interaction";
    return CATEGORY_OF.get(r) || "regulation";
  }
  window.netmedexRelationCategory = categoryOf;

  document.addEventListener("click", function (e) {
    // 1) Category badge button click
    const catBtn = e.target.closest(".rel-cat-btn");
    if (catBtn) {
      e.preventDefault();
      const cat = catBtn.getAttribute("data-cat");
      const isCurrentlyActive = catBtn.classList.contains("active");
      const targetState = !isCurrentlyActive;
      catBtn.classList.toggle("active", targetState);

      const container = document.getElementById("graph-visible-edge-types");
      if (container) {
        const checkboxes = container.querySelectorAll('input[type="checkbox"]');
        checkboxes.forEach((cb) => {
          if (categoryOf(cb.value) === cat && cb.checked !== targetState) {
            cb.click();
          }
        });
      }
      return;
    }

    // 2) Select All click
    const selectAllBtn = e.target.closest("#rel-select-all-btn");
    if (selectAllBtn) {
      e.preventDefault();
      const container = document.getElementById("graph-visible-edge-types");
      if (container) {
        const checkboxes = container.querySelectorAll('input[type="checkbox"]');
        checkboxes.forEach((cb) => {
          if (!cb.checked) cb.click();
        });
      }
      document.querySelectorAll(".rel-cat-btn").forEach((btn) => btn.classList.add("active"));
      const quickCausalBtn = document.getElementById("quick-causal-edges-btn");
      if (quickCausalBtn) { quickCausalBtn.classList.remove("active"); quickCausalBtn.setAttribute("aria-pressed", "false"); }
      window._netmedexCausalOnlyActive = false;
      return;
    }

    // 2b) Causal Only preset click (#rel-causal-only-btn or #quick-causal-edges-btn)
    const causalOnlyBtn = e.target.closest("#rel-causal-only-btn, #quick-causal-edges-btn");
    if (causalOnlyBtn) {
      e.preventDefault();
      // Same categories as the chips: associations and co-mentions are non-causal.
      const nonCausalSet = {
        has: (r) => ["interaction", "cooccurrence", "neutral"].includes(categoryOf(r)),
      };

      const container = document.getElementById("graph-visible-edge-types");
      const quickCausalBtn = document.getElementById("quick-causal-edges-btn");
      const turnOffCausalOnly = Boolean(window._netmedexCausalOnlyActive) && causalOnlyBtn.id === "quick-causal-edges-btn";

      // A co-mention graph (built without Semantic Analysis) has no directional
      // relation at all: applying the preset would hide every edge with no
      // explanation. Leave the view as it is and say why instead.
      if (!turnOffCausalOnly && container) {
        const hasCausal = Array.from(container.querySelectorAll('input[type="checkbox"]')).some((cb) =>
          !nonCausalSet.has(String(cb.value).toLowerCase().trim().replace(/[\s-]+/g, "_")));
        if (!hasCausal) {
          netmedexShowCausalNotice(causalOnlyBtn,
            "This network has no directional (causal) relations — all edges are co-mentions or associations. " +
            "Rebuild it with Semantic Analysis to filter by mechanism.");
          return;
        }
      }
      netmedexShowCausalNotice(causalOnlyBtn, "");
      // Keep any active pathway focus & arranged layout intact: apply_graph_visual_filters
      // automatically filters out hidden non-causal edges from the spotlighted pathways.

      if (container) {
        const checkboxes = container.querySelectorAll('input[type="checkbox"]');
        checkboxes.forEach((cb) => {
          const val = String(cb.value).toLowerCase().trim().replace(/[\s-]+/g, "_");
          const shouldCheck = turnOffCausalOnly ? true : !nonCausalSet.has(val);
          if (cb.checked !== shouldCheck) {
            cb.click();
          }
        });
      }
      window._netmedexCausalOnlyActive = !turnOffCausalOnly;
      if (quickCausalBtn) {
        quickCausalBtn.classList.toggle("active", !turnOffCausalOnly);
        quickCausalBtn.setAttribute("aria-pressed", turnOffCausalOnly ? "false" : "true");
      }
      document.querySelectorAll(".rel-cat-btn").forEach((btn) => {
        const cat = btn.getAttribute("data-cat");
        if (turnOffCausalOnly) {
          btn.classList.add("active");
        } else {
          btn.classList.toggle("active", cat !== "interaction" && cat !== "cooccurrence");
        }
      });
      return;
    }

    // 3) Clear All click
    const clearAllBtn = e.target.closest("#rel-clear-all-btn");
    if (clearAllBtn) {
      e.preventDefault();
      const container = document.getElementById("graph-visible-edge-types");
      if (container) {
        const checkboxes = container.querySelectorAll('input[type="checkbox"]');
        checkboxes.forEach((cb) => {
          if (cb.checked) cb.click();
        });
      }
      document.querySelectorAll(".rel-cat-btn").forEach((btn) => btn.classList.remove("active"));
      const quickCausalBtn = document.getElementById("quick-causal-edges-btn");
      if (quickCausalBtn) { quickCausalBtn.classList.remove("active"); quickCausalBtn.setAttribute("aria-pressed", "false"); }
      window._netmedexCausalOnlyActive = false;
      return;
    }
  });

  // Sync category buttons state when individual checkboxes are checked/unchecked
  document.addEventListener("change", function (e) {
    if (!e.target || !e.target.closest || !e.target.closest("#graph-visible-edge-types")) return;
    const container = document.getElementById("graph-visible-edge-types");
    if (!container) return;
    const checkboxes = Array.from(container.querySelectorAll('input[type="checkbox"]'));
    document.querySelectorAll(".rel-cat-btn").forEach((btn) => {
      const cat = btn.getAttribute("data-cat");
      const hasAnyChecked = checkboxes.some((cb) => cb.checked && categoryOf(cb.value) === cat);
      btn.classList.toggle("active", hasAnyChecked);
    });
  });
})();

// --- INSTANT SIDEBAR TAB SWITCHER ---
// Guarantees immediate zero-lag panel switching on tab click,
// preventing any UI lockup from backend callback queueing.
(function initSidebarTabSwitcher() {
  const hiddenStyle = "position: absolute; top: -9999px; left: -9999px; visibility: hidden; height: 0px; width: 100%; overflow: hidden;";
  const visibleStyle = "display: block;";

  function switchTab(tabName) {
    const searchPanel = document.getElementById("search-panel");
    const graphPanel = document.getElementById("graph-settings-panel");
    const sidebarContainer = document.getElementById("sidebar-container");

    if (tabName === "graph") {
      if (searchPanel) searchPanel.style.cssText = hiddenStyle;
      if (graphPanel) graphPanel.style.cssText = visibleStyle;
      if (sidebarContainer) sidebarContainer.className = "sidebar graph-mode";
    } else if (tabName === "search") {
      if (searchPanel) searchPanel.style.cssText = visibleStyle;
      if (graphPanel) graphPanel.style.cssText = hiddenStyle;
      if (sidebarContainer) sidebarContainer.className = "sidebar";
    }
  }

  document.addEventListener("click", function (e) {
    const navLink = e.target.closest("#sidebar-panel-toggle .nav-link");
    if (!navLink) return;
    const text = (navLink.textContent || "").toLowerCase();
    if (text.includes("graph")) {
      switchTab("graph");
    } else if (text.includes("search")) {
      switchTab("search");
    }
  });

  // Check initial tab on page load
  function syncInitialTab() {
    const activeLink = document.querySelector("#sidebar-panel-toggle .nav-link.active");
    if (activeLink) {
      const text = (activeLink.textContent || "").toLowerCase();
      if (text.includes("graph")) switchTab("graph");
      else if (text.includes("search")) switchTab("search");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncInitialTab);
  } else {
    setTimeout(syncInitialTab, 100);
  }
})();

// Floating Draggable Chat Window Controller
(function () {
  let isDragging = false;
  let hasMoved = false;
  let justDragged = false;
  let startX = 0;
  let startY = 0;
  let startLeft = 0;
  let startTop = 0;
  let activeDialog = null;
  let dragPointerId = null;

  function getModalDialog() {
    return document.getElementById("chat-modal");
  }

  function finishModalDrag() {
    if (isDragging && activeDialog) {
      isDragging = false;
      dragPointerId = null;
      activeDialog.classList.remove("is-dragging");
      if (hasMoved) {
        justDragged = true;
        setTimeout(function () { justDragged = false; }, 60);
      }
      hasMoved = false;
    }
  }

  // Handle Dragging via Header (works in both AI Assistant and free-floating modes)
  document.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    const header = e.target.closest("#chat-modal-header, .floating-chat-header");
    if (!header) return;

    // Ignore clicks on control buttons, inputs, links
    if (e.target.closest("button, .btn, a, input, textarea, summary")) return;

    activeDialog = getModalDialog();
    if (!activeDialog || activeDialog.classList.contains("is-assistant") || activeDialog.classList.contains("is-maximized")) {
      activeDialog = null;
      return;
    }

    const rect = activeDialog.getBoundingClientRect();
    isDragging = true;
    dragPointerId = e.pointerId;
    hasMoved = false;
    startX = e.clientX;
    startY = e.clientY;
    startLeft = rect.left;
    startTop = rect.top;

    e.preventDefault();
  });

  document.addEventListener("pointermove", function (e) {
    if (!isDragging || !activeDialog) return;
    if (dragPointerId !== null && e.pointerId !== dragPointerId) return;

    const dx = e.clientX - startX;
    const dy = e.clientY - startY;

    if (!hasMoved) {
      if (Math.abs(dx) <= 3 && Math.abs(dy) <= 3) return;
      hasMoved = true;
      // Switch from right/bottom CSS position to explicit left/top coordinates
      activeDialog.style.position = "fixed";
      activeDialog.style.right = "auto";
      activeDialog.style.bottom = "auto";
      activeDialog.style.margin = "0";
      activeDialog.classList.add("is-dragging");
    }

    let newLeft = startLeft + dx;
    let newTop = startTop + dy;

    // Viewport bounds: keep header visible within window
    const maxLeft = Math.max(0, window.innerWidth - 120);
    const maxTop = Math.max(0, window.innerHeight - 44);

    newLeft = Math.max(0, Math.min(newLeft, maxLeft));
    newTop = Math.max(0, Math.min(newTop, maxTop));

    activeDialog.style.left = newLeft + "px";
    activeDialog.style.top = newTop + "px";
  });

  document.addEventListener("pointerup", function (e) {
    if (dragPointerId !== null && e.pointerId !== dragPointerId) return;
    finishModalDrag();
  });

  document.addEventListener("pointercancel", function (e) {
    if (dragPointerId !== null && e.pointerId !== dragPointerId) return;
    finishModalDrag();
  });

  // AI assistant (top right of the network) vs free floating window; the
  // internal value "strip" is the assistant. Remembered per browser.
  const LAYOUT_KEY = "netmedex.chatLayout";
  function preferredLayout() {
    try {
      return localStorage.getItem(LAYOUT_KEY) === "float" ? "float" : "strip";
    } catch (err) {
      return "strip";
    }
  }
  // The strip changes the graph's width without a window resize; Cytoscape
  // only re-measures its canvas on window resize.
  let resizeTimer = null;
  function refitGraph() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      window.dispatchEvent(new Event("resize"));
      const cy = typeof netmedexChatGraph === "function" ? netmedexChatGraph() : null;
      if (cy) cy.resize();
    }, 60);
  }
  const WIDTH_KEY = "netmedex.chatStripWidth";
  function applyStripWidth(dialog, width) {
    if (!dialog) return;
    if (width) dialog.style.setProperty("--chat-strip-width", width + "px");
    else dialog.style.removeProperty("--chat-strip-width");
  }
  function storedStripWidth() {
    try {
      const w = parseInt(localStorage.getItem(WIDTH_KEY) || "", 10);
      return w >= 320 ? w : null;
    } catch (err) {
      return null;
    }
  }

  // Drag the strip's left edge to resize it.
  let resizing = null;
  function finishStripResize() {
    if (!resizing) return;
    if (resizing.pointerId !== null && resizing.handle) {
      try { resizing.handle.releasePointerCapture(resizing.pointerId); } catch (err) {}
    }
    document.body.classList.remove("chat-strip-resizing");
    if (resizing.width) {
      try {
        localStorage.setItem(WIDTH_KEY, String(resizing.width));
      } catch (err) {
        /* the width lasts until reload */
      }
    }
    resizing = null;
    refitGraph();
  }
  document.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    const handle = e.target.closest(".chat-strip-resizer");
    if (!handle) return;
    const dialog = getModalDialog();
    if (!dialog || !dialog.classList.contains("is-assistant")) return;
    try { handle.setPointerCapture(e.pointerId); } catch (err) {}
    resizing = {
      dialog: dialog,
      handle: handle,
      pointerId: e.pointerId,
      right: dialog.getBoundingClientRect().right,
    };
    document.body.classList.add("chat-strip-resizing");
    e.preventDefault();
  });
  document.addEventListener("pointermove", function (e) {
    if (!resizing) return;
    if (resizing.pointerId !== null && e.pointerId !== resizing.pointerId) return;
    const max = Math.floor(window.innerWidth * 0.7);
    const width = Math.max(320, Math.min(max, Math.round(resizing.right - e.clientX)));
    resizing.width = width;
    applyStripWidth(resizing.dialog, width);
    if (resizing.dialog.style.left && resizing.dialog.style.left !== "auto") {
      resizing.dialog.style.left = Math.max(0, Math.round(resizing.right - width)) + "px";
    }
  });
  document.addEventListener("pointerup", function (e) {
    if (!resizing) return;
    if (resizing.pointerId !== null && e.pointerId !== resizing.pointerId) return;
    finishStripResize();
  });
  document.addEventListener("pointercancel", function (e) {
    if (!resizing) return;
    if (resizing.pointerId !== null && e.pointerId !== resizing.pointerId) return;
    finishStripResize();
  });

  function applyLayout(dialog, layout) {
    if (!dialog) return;
    applyStripWidth(dialog, storedStripWidth());
    const strip = layout === "strip";
    dialog.classList.toggle("is-assistant", strip);
    // Clear positions and sizes left over from dragging / resizing the other mode.
    ["position", "left", "top", "right", "bottom", "margin", "width", "height"].forEach(
      function (prop) { dialog.style.removeProperty(prop); }
    );
    const icon = document.getElementById("floating-chat-layout-icon");
    if (icon) icon.className = strip ? "bi bi-window" : "bi bi-layout-sidebar";
    const btn = document.getElementById("floating-chat-layout-btn");
    if (btn) {
      btn.title = strip
        ? "Switch to a free floating window / 切換為浮動視窗"
        : "Back to the AI assistant at the top right / 改回右上角 AI 助手";
    }
    refitGraph();
  }

  // Tables in the chat window: give each cell its column name so a table too
  // wide for the window can be shown as one labelled card per row (CSS).
  function labelTables(root) {
    root.querySelectorAll(".message-text table:not(.chat-table-stacked)").forEach(function (table) {
      const heads = Array.from(table.querySelectorAll("thead th")).map(function (th) {
        return th.textContent.trim();
      });
      if (heads.length < 3) return;
      table.querySelectorAll("tbody tr").forEach(function (tr) {
        Array.from(tr.children).forEach(function (td, i) {
          if (heads[i]) td.setAttribute("data-label", heads[i]);
        });
      });
      table.classList.add("chat-table-stacked");
    });
  }

  // Opening, closing and resizing the strip all change the graph's width.
  function watchDialog() {
    const dialog = getModalDialog();
    if (!dialog) {
      setTimeout(watchDialog, 500);
      return;
    }
    applyLayout(dialog, preferredLayout());
    const content = document.getElementById("chat-messages") || dialog;
    labelTables(content);
    new MutationObserver(function () { labelTables(content); }).observe(content, {
      childList: true,
      subtree: true,
    });
    new MutationObserver(function(){ syncOpenClass(); refitGraph(); }).observe(dialog, {
      attributes: true,
      attributeFilter: ["style", "class"],
    });
    if (typeof ResizeObserver === "function") {
      const panel = document.getElementById("graph-panel");
      if (panel) new ResizeObserver(syncOpenClass).observe(panel);
      new ResizeObserver(function () {
        if (dialog.classList.contains("is-assistant")) {syncOpenClass();refitGraph();}
      }).observe(dialog);
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", watchDialog);
  } else {
    watchDialog();
  }

  document.addEventListener("change", event => {
    if (event.target.id !== "nexia-question-index" || !event.target.value) return;
    const box = document.getElementById("chat-messages");
    const turn = box.querySelectorAll(".nexia-turn")[Number(event.target.value) - 1];
    if (turn) {
      turn.open = true;
      turn.querySelector("summary").focus({preventScroll: true});
      box.scrollTop += turn.getBoundingClientRect().top - box.getBoundingClientRect().top - 8;
    }
    event.target.value = "";
  });

  // Keep body.chat-assistant-on in sync with the floating chat modal state;
  // do not auto-open the floating chat modal when a graph is on the canvas,
  // so users stay undisturbed in the Graph panel until they explicitly pop it out.
  function isOpen(dialog) {
    return dialog && dialog.style.display && dialog.style.display !== "none";
  }
  function syncOpenClass() {
    const dialog = getModalDialog();
    const docked = isOpen(dialog) && dialog.classList.contains("is-assistant") &&
      !dialog.classList.contains("is-minimized") && !dialog.classList.contains("is-maximized");
    const panel = document.getElementById("graph-panel");
    const space = panel && dialog && panel.clientWidth - dialog.offsetWidth >= 320;
    document.body.classList.toggle("chat-assistant-on", Boolean(docked && space));
    if (docked) document.body.style.setProperty("--nexia-width", dialog.offsetWidth + "px");
  }
  setInterval(syncOpenClass, 1500);
  function setMinimized(dialog, on) {
    if (on && dialog.classList.contains("is-maximized")) {
      dialog.classList.remove("is-maximized");
      const maxIcon = document.getElementById("floating-chat-maximize-icon");
      if (maxIcon) maxIcon.className = "bi bi-arrows-fullscreen";
      const maxBtn = document.getElementById("floating-chat-maximize-btn");
      if (maxBtn) maxBtn.title = "Reading mode";
    }
    dialog.classList.toggle("is-minimized", on);
    const icon = document.getElementById("floating-chat-minimize-icon");
    if (icon) icon.className = on ? "bi bi-square" : "bi bi-dash-lg";
    const minBtn = document.getElementById("floating-chat-minimize-btn");
    if (minBtn) minBtn.title = on ? "Restore Window" : "Minimize Window";
  }
  document.addEventListener("click", function(e) {
    const menu = document.querySelector(".nexia-menu");
    if (menu && (!menu.contains(e.target) || e.target.closest("button"))) menu.open = false;
    if (e.target.closest("#synthesize-from-view-btn, #expand-chat-btn")) {
      const dialog = getModalDialog();
      if (dialog && dialog.classList.contains("is-minimized")) setMinimized(dialog, false);
    }
  });
  // Minimize, Maximize & Popout Actions
  document.addEventListener("click", function (e) {
    const layoutBtn = e.target.closest("#floating-chat-layout-btn");
    if (layoutBtn) {
      e.stopPropagation();
      const dialog = getModalDialog();
      if (!dialog) return;
      const next = dialog.classList.contains("is-assistant") ? "float" : "strip";
      try {
        localStorage.setItem(LAYOUT_KEY, next);
      } catch (err) {
        /* private mode: the choice lasts until reload */
      }
      if (dialog.classList.contains("is-maximized")) {
        dialog.classList.remove("is-maximized");
        const maxIcon = document.getElementById("floating-chat-maximize-icon");
        if (maxIcon) maxIcon.className = "bi bi-arrows-fullscreen";
      }
      applyLayout(dialog, next);
      return;
    }

    const minBtn = e.target.closest("#floating-chat-minimize-btn");
    if (minBtn) {
      e.stopPropagation();
      const dialog = getModalDialog();
      if (!dialog) return;
      setMinimized(dialog, !dialog.classList.contains("is-minimized"));
      return;
    }

    const maxBtn = e.target.closest("#floating-chat-maximize-btn");
    if (maxBtn) {
      e.stopPropagation();
      const dialog = getModalDialog();
      if (!dialog) return;
      if (dialog.classList.contains("is-minimized")) {
        dialog.classList.remove("is-minimized");
        const minIcon = document.getElementById("floating-chat-minimize-icon");
        if (minIcon) minIcon.className = "bi bi-dash-lg";
      }
      const isMax = dialog.classList.toggle("is-maximized");
      const icon = document.getElementById("floating-chat-maximize-icon");
      if (icon) {
        icon.className = isMax ? "bi bi-fullscreen-exit" : "bi bi-arrows-fullscreen";
      }
      maxBtn.title = isMax ? "Return to graph" : "Reading mode";
      return;
    }

    // If user clicks the header while minimized, restore it (unless they just dragged it)
    const header = e.target.closest("#chat-modal-header, .floating-chat-header");
    if (header && !e.target.closest("button, .btn, a, input, textarea, summary")) {
      if (justDragged) return;
      const dialog = getModalDialog();
      if (dialog && dialog.classList.contains("is-minimized")) {
        dialog.classList.remove("is-minimized");
        const icon = document.getElementById("floating-chat-minimize-icon");
        if (icon) icon.className = "bi bi-dash-lg";
      }
    }
  });

})();

// Highlighted Subnetwork Detector
function netmedexGetHighlightedElements() {
  const cy = netmedexChatGraph();
  if (!cy) return null;

  const totalVisibleNodes = cy.nodes().filter(function (node) {
    return !node.isParent() && node.style("display") !== "none";
  });

  if (!totalVisibleNodes || totalVisibleNodes.length === 0) return null;

  // 1. Explicitly selected nodes
  const selectedNodes = totalVisibleNodes.filter(":selected");

  // 2. Nodes with opacity > 0.5 (dimmed background nodes have opacity 0.2 or 0.06)
  const highOpacityNodes = totalVisibleNodes.filter(function (node) {
    const op = parseFloat(node.style("opacity"));
    return !isNaN(op) && op > 0.5;
  });

  let targetNodes = null;
  if (selectedNodes.length > 0 && selectedNodes.length < totalVisibleNodes.length) {
    targetNodes = selectedNodes;
  } else if (highOpacityNodes.length > 0 && highOpacityNodes.length < totalVisibleNodes.length) {
    targetNodes = highOpacityNodes;
  } else if (Array.isArray(window._netmedexFocusedNodeIds) && window._netmedexFocusedNodeIds.length > 0) {
    const focusedSet = new Set(window._netmedexFocusedNodeIds.map(String));
    const focusedNodes = totalVisibleNodes.filter(function (node) {
      return focusedSet.has(String(node.id()));
    });
    if (focusedNodes.length > 0) {
      targetNodes = focusedNodes;
    }
  }

  if (!targetNodes || targetNodes.length === 0) {
    return null;
  }

  // Find edges exclusively connecting between the targetNodes
  const connectedEdges = targetNodes.connectedEdges().filter(function (edge) {
    if (edge.style("display") === "none") return false;
    const op = parseFloat(edge.style("opacity"));
    if (!isNaN(op) && op <= 0.15) return false;
    return targetNodes.contains(edge.source()) && targetNodes.contains(edge.target());
  });

  return {
    nodes: targetNodes,
    edges: connectedEdges,
    all: targetNodes.union(connectedEdges),
    totalCount: totalVisibleNodes.length
  };
}

window.netmedexGetHighlightedElements = netmedexGetHighlightedElements;

// Edges of the A -> B layout that span several columns (or join two nodes of one column) are
// drawn as polylines through the points netmedexPathwayLrLayout gives them. The bends are
// element-level styles, removed when any other layout runs or a connected node is dragged.
function netmedexApplyPathBends(cy, bends) {
  bends.forEach(function (pts, key) {
    const sep = key.indexOf("\t");
    const a = cy.getElementById(key.slice(0, sep));
    const b = cy.getElementById(key.slice(sep + 1));
    if (!a.length || !b.length || !pts.length) return;
    a.edgesWith(b).forEach(function (edge) {
      const S = edge.source().position();
      const T = edge.target().position();
      const dx = T.x - S.x;
      const dy = T.y - S.y;
      const len = Math.hypot(dx, dy);
      if (len < 1) return;
      const ordered = edge.source().id() === a.id() ? pts : pts.slice().reverse();
      const weights = [];
      const distances = [];
      ordered.forEach(function (p) {
        const px = p.x - S.x;
        const py = p.y - S.y;
        weights.push((px * dx + py * dy) / (len * len));
        distances.push((dx * py - dy * px) / len);
      });
      edge.style({
        "curve-style": "segments",
        "edge-distances": "node-position",
        "segment-weights": weights,
        "segment-distances": distances,
      });
      edge.addClass("lr-bent");
    });
  });
}

function netmedexClearPathBends(cy, edges) {
  const bent = edges || cy.edges(".lr-bent");
  if (!bent || !bent.length) return;
  bent.removeStyle("curve-style edge-distances segment-weights segment-distances");
  bent.removeClass("lr-bent");
}

function netmedexBindPathBendCleanup(cy) {
  if (cy._netmedexBendCleanupBound) return;
  cy._netmedexBendCleanupBound = true;
  cy.on("layoutstart", function () {
    if (!cy._netmedexOwnLayout) netmedexClearPathBends(cy);
  });
  cy.on("grab", "node", function (evt) {
    netmedexClearPathBends(cy, evt.target.connectedEdges(".lr-bent"));
  });
}

function netmedexPathBackbone(paths) {
  return paths.filter(p => p && !p.is_bridge_addition && p.source !== "edge_bridge");
}

function netmedexFlowKey(paths) {
  return paths.length ? JSON.stringify(paths.map(p => [p.finder_click, p.path])) : "";
}

// Dash can publish paths before Cytoscape mounts temporary nodes. Never lay out
// a partial result or apply an old search after Clear or a layout switch.
function netmedexQueuePathFlow(paths) {
  const key = netmedexFlowKey(paths);
  if (window._netmedexLastPathwayLrSig === key) return;
  clearTimeout(window._netmedexAutoLrTimer);
  window._netmedexLastPathwayLrSig = key;
  const ids = new Set(paths.flatMap(p => p.path.map(String)));
  let retries = 25;
  function arrangeWhenReady() {
    window._netmedexAutoLrTimer = null;
    if (window._netmedexLastPathwayLrSig !== key) return;
    if (window._netmedexCurrentLayout !== "pathway_lr" ||
        netmedexFlowKey(netmedexPathBackbone(window._netmedexActivePaths || [])) !== key) {
      window._netmedexLastPathwayLrSig = null;
      return;
    }
    const cy = netmedexChatGraph();
    const ready = cy && Array.from(ids).every(id => {
      const node = cy.getElementById(id);
      return node.length && node.style("display") !== "none";
    });
    if (ready && netmedexArrange("arrange-toggle-btn", "pathway_lr")) return;
    if (retries-- > 0) window._netmedexAutoLrTimer = setTimeout(arrangeWhenReady, 80);
    else window._netmedexLastPathwayLrSig = null;
  }
  window._netmedexAutoLrTimer = setTimeout(arrangeWhenReady, 150);
}

// Subnetwork Re-layout Controller
function netmedexRelayoutSubnetwork(layoutName, repulsion) {
  const cy = netmedexChatGraph();
  if (!cy) return false;

  const requestedLayout = (layoutName || window._netmedexCurrentLayout || "fcose").toLowerCase();
  const activePathsForRelayout = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
  let targetElements = null;
  let targetNodes = null;

  if (requestedLayout === "pathway_lr" && activePathsForRelayout.length > 0) {
    const pathIdSet = new Set();
    for (const item of activePathsForRelayout) {
      if (item && Array.isArray(item.path)) {
        item.path.forEach((pid) => pathIdSet.add(String(pid)));
      }
    }
    if (pathIdSet.size > 0) {
      const pathNodes = cy.nodes().filter(function (n) {
        return !n.isParent() && n.style("display") !== "none" && pathIdSet.has(String(n.id()));
      });
      if (pathNodes && pathNodes.length > 0) {
        targetNodes = pathNodes;
        const pathEdges = pathNodes.connectedEdges().filter(function (e) {
          return e.style("display") !== "none" && pathNodes.contains(e.source()) && pathNodes.contains(e.target());
        });
        targetElements = pathNodes.union(pathEdges);
      }
    }
  }

  if (!targetNodes) {
    const highlighted = netmedexGetHighlightedElements();
    if (highlighted) {
      targetNodes = highlighted.nodes;
      targetElements = highlighted.all;
    } else {
      // Fallback: all visible non-parent nodes if called explicitly
      const allVis = cy.nodes().filter(function (n) {
        return !n.isParent() && n.style("display") !== "none";
      });
      if (!allVis || allVis.length === 0) return false;
      targetNodes = allVis;
      const allEdges = allVis.connectedEdges().filter(function (e) {
        return e.style("display") !== "none";
      });
      targetElements = allVis.union(allEdges);
    }
  }

  if (!targetNodes || targetNodes.length === 0) return false;

  if (targetNodes.length === 1) {
    netmedexFocusCollection(cy, targetNodes, 100, 1.45);
    return true;
  }

  if (layoutName) {
    window._netmedexCurrentLayout = layoutName;
  }
  const name = (layoutName || window._netmedexCurrentLayout || "fcose").toLowerCase();
  const rep = (typeof repulsion === "number" && repulsion > 0) ? repulsion : 90000;
  const isSmallSubnetwork = targetNodes.length <= 80;

  cy.stop();
  netmedexClearPathBends(cy);
  let pathwayBends = null; // set by pathway_lr: edges routed through their dummy points

  let layoutOptions = {
    name: "cose",
    animate: true,
    animationDuration: 650,
    fit: true,
    padding: 80,
    randomize: isSmallSubnetwork,
    componentSpacing: 110,
    nodeRepulsion: rep,
    nodeOverlap: 40,
    idealEdgeLength: 160,
    edgeElasticity: 100,
    gravity: 0.25,
    nodeDimensionsIncludeLabels: true,
  };

  if (name === "circle") {
    layoutOptions = {
      name: "circle",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      avoidOverlap: true,
      spacingFactor: 1.45,
      nodeDimensionsIncludeLabels: true,
    };
  } else if (name === "concentric") {
    layoutOptions = {
      name: "concentric",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      minNodeSpacing: 80,
      spacingFactor: 1.3,
      avoidOverlap: true,
      nodeDimensionsIncludeLabels: true,
    };
  } else if (name === "pathway_lr") {
    // Sugiyama layered A -> B drawing with crossing reduction (assets/pathway_layout.js).
    const activePaths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
    const backbonePaths = netmedexPathBackbone(activePaths);
    const layoutPaths = backbonePaths.length > 0 ? backbonePaths : activePaths;
    const roots = Array.isArray(window._netmedexActiveSubnetworkRoots)
      ? window._netmedexActiveSubnetworkRoots.map(String) : [];
    const ids = targetNodes.map((n) => String(n.id()));
    ids.sort((x, y) => (roots.includes(y) ? 1 : 0) - (roots.includes(x) ? 1 : 0));
    const degree = {};
    targetNodes.forEach((n) => { degree[String(n.id())] = n.degree(false) || 0; });
    const result = netmedexPathwayLrLayout({
      nodes: ids,
      // Only edges the user can see: Find Paths dims every non-path edge to near-invisible,
      // and routing those would bend the drawing around lines nobody sees.
      edges: targetElements.edges().filter((e) => {
        const op = parseFloat(e.style("opacity"));
        return isNaN(op) || op > 0.15;
      }).map((e) => [String(e.source().id()), String(e.target().id())]),
      paths: layoutPaths.map((p) => (p && Array.isArray(p.path) ? p.path.map(String) : [])),
      degree,
    });
    const bb = targetNodes.boundingBox();
    const originX = (bb && Number.isFinite(bb.x1)) ? bb.x1 : 0;
    const centerY = (bb && Number.isFinite(bb.y1) && Number.isFinite(bb.y2)) ? (bb.y1 + bb.y2) / 2 : 0;
    const shift = (p) => ({ x: originX + p.x, y: centerY + p.y });
    const posMap = new Map();
    result.positions.forEach((p, id) => posMap.set(id, shift(p)));
    pathwayBends = new Map();
    result.bends.forEach((pts, key) => pathwayBends.set(key, pts.map(shift)));

    layoutOptions = {
      name: "preset",
      positions: function (node) {
        return posMap.get(String(node.id())) || node.position();
      },
      animate: true,
      animationDuration: 550,
      fit: true,
      padding: 80,
    };
  } else if (name === "hierarchical") {
    // Infer upstream root nodes (A in A -> B -> C) for top-down biological cascade
    const candidateRootIds = Array.isArray(window._netmedexActiveSubnetworkRoots)
      ? window._netmedexActiveSubnetworkRoots.map(String)
      : [];
    let rootNodes = targetNodes.filter(function (n) {
      return candidateRootIds.includes(String(n.id()));
    });
    if (!rootNodes || rootNodes.length === 0) {
      // Fallback: nodes in targetNodes with zero incoming edges within targetElements
      const inDegreeZero = targetNodes.filter(function (n) {
        const inc = n.incomers("edge").filter(function (e) {
          return targetElements.contains(e);
        });
        return inc.length === 0;
      });
      if (inDegreeZero && inDegreeZero.length > 0 && inDegreeZero.length < targetNodes.length) {
        rootNodes = inDegreeZero;
      } else {
        rootNodes = targetNodes.eq(0);
      }
    }
    layoutOptions = {
      name: "breadthfirst",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      directed: true,
      circle: false,
      avoidOverlap: true,
      spacingFactor: 1.75,
      nodeDimensionsIncludeLabels: true,
      roots: rootNodes,
    };
  } else if (name === "breadthfirst") {
    layoutOptions = {
      name: "breadthfirst",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      directed: false,
      circle: false,
      avoidOverlap: true,
      spacingFactor: 1.6,
      nodeDimensionsIncludeLabels: true,
    };
  } else if (name === "grid") {
    layoutOptions = {
      name: "grid",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      avoidOverlap: true,
      condense: false,
      spacingFactor: 1.35,
      nodeDimensionsIncludeLabels: true,
    };
  } else if (name === "random") {
    layoutOptions = {
      name: "random",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
    };
  } else if (name === "preset") {
    netmedexFocusCollection(cy, targetNodes, 90, 1.45);
    return true;
  } else if (name === "cose") {
    // Keep the cose layoutOptions defined above
  } else {
    // fcose (default) with hub-aware spacing & overlap removal
    const hasFcose = typeof cy.layout({ name: "fcose" }) !== "undefined";
    const baseEdgeLen = isSmallSubnetwork ? 185 : 155;
    layoutOptions = {
      name: hasFcose ? "fcose" : "cose",
      animate: true,
      animationDuration: 650,
      fit: true,
      padding: 80,
      randomize: isSmallSubnetwork,
      quality: "default",
      nodeSeparation: isSmallSubnetwork ? 165 : 135,
      idealEdgeLength: hasFcose
        ? (edge) => Math.min(300, baseEdgeLen + Math.round(16 * Math.sqrt((edge.source().degree(false) || 1) + (edge.target().degree(false) || 1))))
        : baseEdgeLen,
      nodeRepulsion: hasFcose
        ? (node) => Math.round(rep * (1 + 0.18 * Math.min(node.degree(false) || 1, 25)))
        : rep,
      edgeElasticity: 0.45,
      gravity: isSmallSubnetwork ? 0.06 : 0.10,
      gravityRange: 3.8,
      numIter: isSmallSubnetwork ? 2500 : 1100,
      tile: true,
      tilingPaddingVertical: 80,
      tilingPaddingHorizontal: 80,
      nodeDimensionsIncludeLabels: true,
    };
  }

  try {
    // Use bounded focus after layout instead of unclamped fit so 1-2 node subnetworks
    // never blow up to 1000%+ zoom.
    layoutOptions.fit = false;
    netmedexBindPathBendCleanup(cy);
    cy._netmedexOwnLayout = true;
    const layout = targetElements.layout(layoutOptions);
    if (layout && typeof layout.one === "function") {
      layout.one("layoutstop", function () {
        cy._netmedexOwnLayout = false;
        try {
          // pathway_lr already guarantees column spacing & dummy routing; shifting
          // nodes afterwards would desync pathwayBends from their endpoint positions.
          if (!pathwayBends) netmedexResolveNodeOverlaps(cy, targetNodes);
          if (pathwayBends) netmedexApplyPathBends(cy, pathwayBends);
          netmedexFocusCollection(cy, targetNodes, 90, 1.45);
        } catch (e) { }
      });
    } else {
      setTimeout(function () {
        try {
          netmedexResolveNodeOverlaps(cy, targetNodes);
          netmedexFocusCollection(cy, targetNodes, 90, 1.45);
        } catch (e) { }
      }, 700);
    }
    layout.run();
    return true;
  } catch (err) {
    console.warn("Subnetwork layout execution warning:", err);
    try {
      const fallbackLayout = targetElements.layout({
        name: "cose",
        animate: true,
        animationDuration: 500,
        fit: true,
        padding: 70,
      });
      fallbackLayout.run();
      return true;
    } catch (e2) {
      return false;
    }
  }
}

window.netmedexRelayoutSubnetwork = netmedexRelayoutSubnetwork;

// Re-layout and A->B->C Flow are on/off toggles (one at a time). Turning one on
// remembers where the nodes were; turning it off puts them back. A graph rebuild
// (nodes or edges added/removed) draws fresh positions, so both go back to off.
const NETMEDEX_ARRANGE_BUTTONS = {
  "arrange-toggle-btn": null, // the layout chosen in the dropdown next to it
};
window._netmedexArrange = { mode: null, saved: null };

function netmedexSetToggleButton(id, on) {
  const btn = document.getElementById(id);
  if (!btn) return;
  btn.classList.toggle("active", Boolean(on));
  btn.setAttribute("aria-pressed", on ? "true" : "false");
}
window.netmedexSetToggleButton = netmedexSetToggleButton;

function netmedexResetArrange() {
  window._netmedexArrange = { mode: null, saved: null };
  Object.keys(NETMEDEX_ARRANGE_BUTTONS).forEach((id) => netmedexSetToggleButton(id, false));
}

function netmedexWatchGraphRebuild(cy) {
  if (!cy || cy._netmedexArrangeHooked) return;
  cy._netmedexArrangeHooked = true;
  cy.on("add remove", function () {
    if (window._netmedexArrange.mode) netmedexResetArrange();
    // New positions: Isolate arranges the new graph again.
    window._netmedexIsolateKey = null;
  });
}

// Every automatic or manual re-arrangement goes through here, so the
// positions from before the first one are kept and can be put back:
//   arrange-toggle-btn - the Arrange toggle (layout from the dropdown next to it)
//   "search"  - Enter in Search Nodes; clearing the search puts nodes back
//   "isolate" - Isolate switched on; switching it off puts nodes back
// A button mode takes precedence over an automatic one.
function netmedexCurrentArrangeSig() {
  const paths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
  const pSig = paths.map((p) => ((p && p.path) || []).join(">")).join("|");
  const fNodes = Array.isArray(window._netmedexFocusedNodeIds) ? window._netmedexFocusedNodeIds.slice().sort().join(",") : "";
  return `${window._netmedexCurrentLayout || ""}|${pSig}|${fNodes}`;
}

function netmedexArrange(mode, layoutName, repulsion) {
  const cy = netmedexChatGraph();
  if (!cy) return false;
  netmedexWatchGraphRebuild(cy);
  const state = window._netmedexArrange;
  let saved = state.saved;
  if (!saved) {
    saved = {};
    cy.nodes().forEach(function (n) {
      if (!n.isParent()) saved[n.id()] = { x: n.position("x"), y: n.position("y") };
    });
  }
  const layout = layoutName || NETMEDEX_ARRANGE_BUTTONS[mode] || undefined;
  if (!netmedexRelayoutSubnetwork(layout, repulsion)) return false;
  const isButton = (m) => Object.prototype.hasOwnProperty.call(NETMEDEX_ARRANGE_BUTTONS, m);
  const next = isButton(mode) || !isButton(state.mode) ? mode : state.mode;
  window._netmedexArrange = { mode: next, saved: saved, sig: netmedexCurrentArrangeSig() };
  Object.keys(NETMEDEX_ARRANGE_BUTTONS).forEach((id) => netmedexSetToggleButton(id, id === next));
  return true;
}
window.netmedexArrange = netmedexArrange;

function netmedexEndAutoArrange(mode) {
  if (window._netmedexArrange.mode === mode) netmedexRestoreArrange();
}
window.netmedexEndAutoArrange = netmedexEndAutoArrange;

function netmedexRestoreArrange() {
  const cy = netmedexChatGraph();
  const saved = window._netmedexArrange.saved;
  if (cy && saved) {
    cy.stop();
    cy.batch(function () {
      cy.nodes().forEach(function (n) {
        const p = saved[n.id()];
        if (p && !n.isParent()) n.animate({ position: p }, { duration: 500 });
      });
    });
    setTimeout(function () {
      try { netmedexFocusCollection(cy, cy.nodes(":visible"), 60, 1.45); } catch (e) { }
    }, 550);
  }
  netmedexResetArrange();
}

document.addEventListener("click", function (e) {
  const btn = e.target.closest("#arrange-toggle-btn");
  if (!btn) return;
  e.preventDefault();
  const cy = netmedexChatGraph();
  if (!cy) return;
  netmedexWatchGraphRebuild(cy);
  const state = window._netmedexArrange;
  const curSig = netmedexCurrentArrangeSig();
  // Only toggle OFF (restore) if the exact same focus/layout is already arranged;
  // if the paths or focused nodes changed since last arrange, re-arrange immediately on click 1!
  if (state.mode === btn.id && state.sig === curSig) {
    netmedexRestoreArrange();
    return;
  }
  // Positions from before the first arrangement are kept, so switching
  // between Re-layout and Flow still returns to the original view.
  netmedexArrange(btn.id);
});

function netmedexUnclutterGraph() {
  const cy = netmedexChatGraph();
  if (!cy) return false;
  const visElements = cy.elements(":visible");
  const visNodes = visElements.nodes();
  if (!visNodes || visNodes.length === 0) return false;

  const repSlider = document.querySelector("#fcose-node-repulsion");
  let rep = 110000;
  if (repSlider && Number.isFinite(Number(repSlider.value))) {
    rep = Math.max(90000, Number(repSlider.value));
  }
  const hasFcose = typeof cy.layout({ name: "fcose" }) !== "undefined";
  const baseEdgeLen = visNodes.length <= 120 ? 190 : 155;

  cy.stop();
  const layoutOpts = hasFcose ? {
    name: "fcose",
    animate: true,
    animationDuration: 650,
    fit: false,
    padding: 70,
    randomize: true,
    quality: "default",
    nodeSeparation: 165,
    idealEdgeLength: (edge) => Math.min(310, baseEdgeLen + Math.round(16 * Math.sqrt((edge.source().degree(false) || 1) + (edge.target().degree(false) || 1)))),
    nodeRepulsion: (node) => Math.round(rep * (1 + 0.18 * Math.min(node.degree(false) || 1, 25))),
    edgeElasticity: 0.45,
    gravity: 0.06,
    gravityRange: 3.8,
    numIter: visNodes.length <= 200 ? 2000 : 1000,
    tile: true,
    tilingPaddingVertical: 85,
    tilingPaddingHorizontal: 85,
    nodeDimensionsIncludeLabels: true,
  } : {
    name: "cose",
    animate: true,
    animationDuration: 650,
    fit: false,
    padding: 70,
    randomize: true,
    nodeRepulsion: rep,
    idealEdgeLength: baseEdgeLen,
    nodeOverlap: 40,
    componentSpacing: 110,
    gravity: 0.15,
    nodeDimensionsIncludeLabels: true,
  };

  try {
    const layout = visElements.layout(layoutOpts);
    if (layout && typeof layout.one === "function") {
      layout.one("layoutstop", function () {
        try {
          netmedexResolveNodeOverlaps(cy, visNodes);
          if (!cy.nodes(":parent").length) netmedexPackComponents(cy);
          netmedexFocusCollection(cy, visNodes, 65, 1.45);
        } catch (e) { }
      });
    }
    layout.run();
    return true;
  } catch (e) {
    console.warn("Unclutter layout error:", e);
    return false;
  }
}

document.addEventListener("click", function (e) {
  const btn = e.target.closest("#graph-unclutter-btn");
  if (!btn) return;
  e.preventDefault();
  netmedexUnclutterGraph();
});

// Also trigger subnetwork relayout when user presses Enter in Search Nodes input
document.addEventListener("keydown", function (e) {
  if (e.key === "Enter" && e.target && e.target.id === "graph-node-search") {
    setTimeout(function () {
      if (e.target.value.trim()) netmedexArrange("search");
    }, 300);
  }
});
document.addEventListener("input", function (e) {
  if (e.target && e.target.id === "graph-node-search" && !e.target.value.trim()) {
    if (window._netmedexArrange && window._netmedexArrange.saved) {
      netmedexRestoreArrange();
    } else {
      netmedexEndAutoArrange("search");
    }
  }
});

// Clearing Path Finder also glides nodes back to their pre-arrange topology once temporary nodes are reverted.
document.addEventListener("click", function (e) {
  if (e.target && e.target.closest("#path-clear-btn")) {
    if (window._netmedexAutoLrTimer) {
      clearTimeout(window._netmedexAutoLrTimer);
      window._netmedexAutoLrTimer = null;
    }
    window._netmedexLastPathwayLrSig = null;
    window._netmedexCurrentLayout = "fcose";
    setTimeout(function () {
      if (typeof netmedexRestoreArrange === "function" && window._netmedexArrange && window._netmedexArrange.saved) {
        netmedexRestoreArrange();
      }
    }, 300);
  }
});

// Surface Undo confirmation visibly on the canvas even when #node-info-container is hidden.
(function netmedexBindCanvasUndoToast() {
  let toastTimer = null;
  function showUndoToast(text) {
    if (!text) return;
    const host = document.getElementById("cytoscape-graph") || document.body;
    let el = document.getElementById("netmedex-canvas-undo-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "netmedex-canvas-undo-toast";
      el.setAttribute("role", "status");
      el.style.cssText = [
        "position:absolute",
        "bottom:16px",
        "left:50%",
        "transform:translateX(-50%)",
        "z-index:1100",
        "background:rgba(15,23,42,0.9)",
        "color:#f8fafc",
        "padding:6px 14px",
        "border-radius:999px",
        "font-size:0.8rem",
        "font-weight:500",
        "box-shadow:0 4px 14px rgba(15,23,42,0.22)",
        "pointer-events:none",
        "display:none",
      ].join(";");
      host.appendChild(el);
    }
    el.textContent = text;
    el.style.display = "block";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.style.display = "none"; }, 3600);
  }
  function attach() {
    const statusEl = document.getElementById("expand-node-status");
    if (!statusEl || statusEl._undoToastBound) return;
    statusEl._undoToastBound = true;
    let lastMsg = "";
    new MutationObserver(function () {
      const msg = (statusEl.textContent || "").trim();
      if (!msg || msg === lastMsg) return;
      lastMsg = msg;
      if (/^(Removed |Nothing (?:unpinned )?to undo)/i.test(msg)) {
        showUndoToast(msg);
      }
    }).observe(statusEl, { childList: true, characterData: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", attach);
  else attach();
  setInterval(attach, 2000);
})();


// Graph tab sections (<details class="graph-section">): remember which ones the
// user opened or closed, per browser. Storage may be unavailable (private
// windows, blocked site data) -- the sections then just use their defaults.
(function netmedexInitGraphSections() {
  const KEY = "netmedex.graphSections";
  const read = () => {
    try { return JSON.parse(window.localStorage.getItem(KEY) || "{}") || {}; } catch (e) { return {}; }
  };
  const write = (state) => {
    try { window.localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* ignore */ }
  };
  const restore = () => {
    const state = read();
    document.querySelectorAll("details.graph-section[id]").forEach((el) => {
      if (el.dataset.netmedexRestored) return;
      el.dataset.netmedexRestored = "1";
      if (Object.prototype.hasOwnProperty.call(state, el.id)) el.open = Boolean(state[el.id]);
    });
  };
  document.addEventListener("toggle", (event) => {
    const el = event.target;
    if (!el || !el.classList || !el.classList.contains("graph-section") || !el.id) return;
    if (!el.dataset.netmedexRestored) return;
    const state = read();
    state[el.id] = el.open;
    write(state);
  }, true);
  // Dash renders the layout after this script runs; restore once it appears.
  const observer = new MutationObserver(() => {
    if (document.querySelector("details.graph-section[id]")) restore();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
})();


// Save the network as drawn (current layout, filters, highlights) as an image.
// Camera menu over the canvas + "Image (PNG)" in the Export section.
//   whole network: every visible element at up to ~6000 px on the long side
//   current view:  what is on screen, at 3x the screen resolution
// A margin is added so labels at the edge are not cut off.
function netmedexSaveGraphImage(opts) {
  const cy = netmedexChatGraph();
  if (!cy || cy.nodes(":visible").length === 0) return false;
  const format = opts.format === "jpg" ? "jpg" : "png";
  const transparent = Boolean(opts.transparent) && format === "png";
  const full = opts.full !== false;
  let scale = 3;
  if (full) {
    const bb = cy.elements(":visible").boundingBox({ includeLabels: true });
    const longSide = Math.max(bb.w, bb.h, 1);
    scale = Math.max(1, Math.min(4, 6000 / longSide));
  }
  const params = { full: full, scale: scale, output: "base64uri" };
  if (!transparent) params.bg = "#ffffff";
  const uri = format === "jpg" ? cy.jpg(Object.assign(params, { quality: 0.95 })) : cy.png(params);

  const stamp = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const name = "netmedex_network_" + stamp.getFullYear() + pad(stamp.getMonth() + 1) + pad(stamp.getDate()) +
    "-" + pad(stamp.getHours()) + pad(stamp.getMinutes()) + (full ? "" : "_view") + "." + format;

  const img = new Image();
  img.onload = function () {
    const margin = Math.round(30 * scale);
    const canvas = document.createElement("canvas");
    canvas.width = img.width + 2 * margin;
    canvas.height = img.height + 2 * margin;
    const ctx = canvas.getContext("2d");
    if (!transparent) {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
    }
    ctx.drawImage(img, margin, margin);
    canvas.toBlob(function (blob) {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
    }, format === "jpg" ? "image/jpeg" : "image/png", 0.95);
  };
  img.src = uri;
  return true;
}
window.netmedexSaveGraphImage = netmedexSaveGraphImage;

document.addEventListener("click", function (e) {
  const item = e.target.closest(
    "#snapshot-png-full, #snapshot-png-view, #snapshot-png-transparent, #snapshot-jpg-full, #export-btn-png"
  );
  if (!item) return;
  e.preventDefault();
  const options = {
    "snapshot-png-full": { full: true },
    "export-btn-png": { full: true },
    "snapshot-png-view": { full: false },
    "snapshot-png-transparent": { full: true, transparent: true },
    "snapshot-jpg-full": { full: true, format: "jpg" },
  }[item.id];
  netmedexSaveGraphImage(options);
});


// Paths named in a chat reply are clickable: "A —[inhibits]→ B",
// "**A** —[rel]→ **B**", "`A` —[rel]→ `B` —[rel]→ `C`", "A → B → C: [PMID]".
// A click asks the server (chat_path_show.py) to match the names to graph
// nodes, add any that are not in the current view, and highlight the path.
(function netmedexChatPathLinks() {
  const EXPLICIT_ARROW = /\s*(?:[—–―─－-]+\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*(?:→|->|⟶|[—–―─－-]+)|(?:←|<-|⟵)\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*[—–―─－-]+|→|⟶|->|←|⟵|<-|↔|⟷|<->)\s*/;
  const FULL_ARROW = /\s*(?:[—–―─－-]+\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*(?:→|->|⟶|[—–―─－-]+)|(?:←|<-|⟵)\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*[—–―─－-]+|→|⟶|->|←|⟵|<-|↔|⟷|<->)\s*|\s+[—–―─－]\s+/;
  const SPACED_DASH_RE = /\s+[—–―─－]\s+/g;
  const PATH_LABEL_PREFIX_RE = /^(?:P\d+|Graph Path|圖譜路徑|Causal Path|因果路徑|Causal Chain|因果鏈|Path|路徑|グラフパス|因果パス|主要経路|経路|그래프 경로|인과 경로|경로)\s*[:：]/i;
  const BLOCKS = "li, p, h3, h4, h5, td";

  // Text of the element itself, without nested lists, tables or code blocks.
  function ownText(el) {
    const clone = el.cloneNode(true);
    clone.querySelectorAll("ul, ol, table, pre").forEach((n) => n.remove());
    return clone.textContent || "";
  }

  const PROSE_PREFIX_RE = /^(?:推測原因|意義|假說|核心結論|備註|說明|結論|rationale|note|summary)\s*$/i;
  const PROSE_SEGMENT_RE = /(?:缺乏|沒有|無直接|邊緣是|文獻支持|表明|可能|透過|通過|因此|因為|但是|然而|單篇研究|多篇研究|綜述文獻|lack of|without direct|suggests that|supported by|single-paper|cross-paper)/i;

  function pathNames(text, el) {
    // Saved answers can contain literal Markdown escapes in inline code.
    const raw = String(text || "").replace(/\\([\[\]])/g, "$1").trim();
    if (!raw) return null;
    const hasExplicit = EXPLICIT_ARROW.test(raw);
    const dashMatches = raw.match(SPACED_DASH_RE) || [];
    if (
      !hasExplicit &&
      !(dashMatches.length >= 1 && PATH_LABEL_PREFIX_RE.test(raw)) &&
      !(el && el.tagName === "TD" && dashMatches.length >= 2)
    ) {
      return null;
    }
    const splitter = dashMatches.length ? FULL_ARROW : EXPLICIT_ARROW;
    const parts = raw.split(splitter).map((s) => s.trim());
    if (parts.length < 2) return null;
    const rawFirstColon = parts[0].split(/[:：]/);
    if (rawFirstColon.length > 1 && PROSE_PREFIX_RE.test(rawFirstColon[0].trim())) {
      return null;
    }
    const names = parts.map(function (part, i) {
      let s = part;
      if (i === 0) {
        s = s.split(/[:：]/).pop();               // "因果路徑：A" or "P4：A"
        s = s.replace(/^P\d+(?:[.)]\s*|\s+)/i, "");
      }
      if (i === parts.length - 1) s = s.replace(/\s+PMID\s*[:：]\s*\d+.*$/i, "").split(/[:：\[［【,;，；]/)[0]; // "B: [PMID:..], relation: x"
      s = s.replace(/^[•\-\s]+/, "").replace(/[*`]/g, "").trim();
      return s;
      // A segment longer than ~55 characters is a sentence around an arrow, not a name.
    }).filter((s) => s.length >= 2 && s.length <= 55 && !/^[A-Z]$/.test(s) && !PROSE_SEGMENT_RE.test(s));
    return names.length === parts.length && names.length >= 2 ? names : null;
  }

  function markPath(el, names) {
    el.classList.add("chat-path-line");
    el.dataset.pathNames = JSON.stringify(names);
    el.title = "Show this path on the network / 在網路中顯示此路徑";
  }

  // Each inline code span can be a complete route. Never concatenate routes
  // across PMID links, or mistake individually formatted node names for routes.
  function markInlinePaths(block) {
    let found = false;
    for (const code of block.querySelectorAll("code")) {
      if (code.closest("pre, a, button") || code.closest(BLOCKS) !== block) continue;
      const parts = code.textContent.split(/([;；])/);
      const routes = parts.map(text => pathNames(text, block));
      if (!routes.some(Boolean)) continue;
      if (parts.length === 1) {
        markPath(code, routes[0]);
      } else {
        // Some answers wrap several routes in one inline code span.
        code.replaceChildren(...parts.map((text, index) => {
          if (!routes[index]) return text;
          const span = document.createElement("span");
          span.textContent = text;
          markPath(span, routes[index]);
          return span;
        }));
      }
      found = true;
    }
    return found;
  }

  function scan() {
    document.querySelectorAll(
      "#chat-messages .chat-message-assistant .message-text"
    ).forEach(function (root) {
      root.querySelectorAll(BLOCKS).forEach(function (el) {
        if (el.dataset.pathChecked) return;
        const text = ownText(el);
        if (!text || !text.trim()) return;
        el.dataset.pathChecked = "1";
        if (markInlinePaths(el)) return;
        const names = pathNames(text, el);
        if (names) markPath(el, names);
      });
    });
  }

  let scanTimer = null;
  new MutationObserver(function () {
    clearTimeout(scanTimer);
    scanTimer = setTimeout(scan, 150);
  }).observe(document.documentElement, { childList: true, subtree: true });
  setTimeout(scan, 200);

  let toastTimer = null;
  function toast(text, anchor) {
    if (!text) return;
    let el = document.querySelector(".chat-path-toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "chat-path-toast";
      document.body.appendChild(el);
    }
    el.textContent = text;
    const r = anchor ? anchor.getBoundingClientRect() : { left: 20, bottom: 60 };
    el.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 430)) + "px";
    el.style.top = Math.min(r.bottom + 6, window.innerHeight - 60) + "px";
    el.style.display = "block";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.style.display = "none"; }, 4500);
  }

  const pendingByNonce = new Map();
  let nonceSeq = 1;
  function nextNonce() {
    nonceSeq += 1;
    return Date.now() * 1000 + (nonceSeq % 1000);
  }

  function revealPathGraph(line) {
    const dialog = line.closest("#chat-modal");
    if (!dialog || dialog.classList.contains("is-minimized")) return;
    if (window.innerWidth < 980) {
      document.getElementById("floating-chat-minimize-btn")?.click();
    } else if (dialog.classList.contains("is-maximized")) {
      document.getElementById("floating-chat-maximize-btn")?.click();
    }
  }

  function snapshotPreChatFocus(cy) {
    if (!cy || window._netmedexPreChatFocus) return;
    const curPaths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
    const nonChatPaths = curPaths.filter((p) => p && p.source !== "chat_entity" && p.source !== "chat_text");
    window._netmedexPreChatFocus = {
      paths: nonChatPaths,
      zoom: cy.zoom(),
      pan: { x: cy.pan("x"), y: cy.pan("y") },
    };
  }
  window.netmedexSnapshotPreChatFocus = snapshotPreChatFocus;

  function tryInstantHighlightOnCanvas(cy, names) {
    if (!cy || !Array.isArray(names) || names.length < 2) return null;
    if (typeof netmedexFindByName !== "function") return null;
    const matched = [];
    for (const nm of names) {
      const hits = netmedexFindByName(cy, nm).filter(function (n) {
        return n.style("display") !== "none" && !n.hasClass("filtered-hidden");
      });
      if (!hits || !hits.length) return null;
      matched.push(hits[0]);
    }
    // Check that every consecutive pair already has a direct visible edge on the canvas.
    for (let i = 0; i < matched.length - 1; i++) {
      const a = String(matched[i].id());
      const b = String(matched[i + 1].id());
      if (a === b) continue;
      const direct = cy.edges().filter((ed) => {
        if (ed.style("display") === "none") return false;
        const s = String(ed.data("source"));
        const t = String(ed.data("target"));
        return (s === a && t === b) || (s === b && t === a);
      });
      if (!direct.length) return null;
    }
    const cyIds = [];
    const resolvedNames = [];
    for (const node of matched) {
      const nid = String(node.id());
      if (!cyIds.length || cyIds[cyIds.length - 1] !== nid) {
        cyIds.push(nid);
        resolvedNames.push(node.data("name") || node.data("label") || nid);
      }
    }
    return cyIds.length ? { cyIds, resolvedNames } : null;
  }

  document.addEventListener("click", function (e) {
    const snapCard = e.target.closest && e.target.closest(".chat-view-snapshot-card");
    if (snapCard) {
      const dash = window.dash_clientside;
      if (!dash || typeof dash.set_props !== "function") return;
      let state;
      try { state = JSON.parse(snapCard.getAttribute("data-snapshot-state") || "{}"); } catch (err) { return; }
      if (!state || !Array.isArray(state.visible_raw_ids) || state.visible_raw_ids.length === 0) {
        toast("Snapshot state unavailable.", snapCard);
        return;
      }
      document.querySelectorAll(
        ".chat-view-snapshot-card.active, .chat-path-line.active, .path-focus-btn.active, .entity-focus-btn.active, .chat-entity-chip.active"
      ).forEach((el) => {
        el.classList.remove("active");
        if (el.hasAttribute("aria-pressed")) el.setAttribute("aria-pressed", "false");
      });
      window._netmedexPreChatFocus = null;
      const nonce = nextNonce();
      const timeoutTimer = setTimeout(function () {
        const stale = pendingByNonce.get(nonce);
        if (!stale) return;
        pendingByNonce.delete(nonce);
        if (stale.line) stale.line.classList.remove("pending");
        toast("View restore timed out — please try again.", stale.line);
      }, 15000);
      pendingByNonce.set(nonce, { line: snapCard, autoSync: false, timer: timeoutTimer });
      snapCard.classList.add("pending");
      dash.set_props("restore-view-snapshot-request", {
        data: { nonce: nonce, state: state },
      });
      return;
    }

    const line = e.target.closest(".chat-path-line");
    if (!line) return;
    // Clicks in the evidence list under a path, or on links and buttons, are not path clicks.
    const nested = e.target.closest("ul, ol, a, button, table");
    if (nested && line.contains(nested) && nested !== line) return;
    if (line.classList.contains("active")) {
      line.classList.remove("active");
      netmedexClearPathFocus();
      return;
    }
    let names;
    try { names = JSON.parse(line.dataset.pathNames || "[]"); } catch (err) { return; }
    if (names.length) {
      const cy = netmedexChatGraph();
      snapshotPreChatFocus(cy);
      const instant = tryInstantHighlightOnCanvas(cy, names);
      const dash = window.dash_clientside;
      if (instant && dash && typeof dash.set_props === "function") {
        document.querySelectorAll(
          ".path-focus-btn.active, .entity-focus-btn.active, .chat-path-line.active, .chat-entity-chip.active, .chat-view-snapshot-card.active"
        ).forEach((b) => {
          b.classList.remove("active");
          if (b.hasAttribute("aria-pressed")) b.setAttribute("aria-pressed", "false");
        });
        line.classList.add("active");
        revealPathGraph(line);
        dash.set_props("twohop-highlight-paths", {
          data: [{
            path: instant.cyIds,
            names: instant.resolvedNames,
            keep_context: false,
            source: "chat_text",
          }],
        });
        toast(instant.resolvedNames.join(" → "), line);
        return;
      }
      requestPath({ names: names }, line);
    }
  });

  // Ask the server to add a path's missing nodes next to it and highlight it.
  // Used by reply lines (names) and by Find Bridges pills (graph ids).
  function requestPath(payload, anchor) {
    const dash = window.dash_clientside;
    const cy = netmedexChatGraph();
    if (!dash || typeof dash.set_props !== "function" || !cy) return false;
    const positions = {};
    cy.nodes().forEach(function (n) {
      const raw = n.data("raw_node_id");
      if (raw != null && !n.isParent()) positions[String(raw)] = n.position();
    });
    const ext = cy.extent();
    const nonce = nextNonce();
    const isAutoSync = Boolean(payload && payload.auto_sync);
    const timeoutTimer = setTimeout(function () {
      const stale = pendingByNonce.get(nonce);
      if (!stale) return;
      pendingByNonce.delete(nonce);
      if (stale.line) stale.line.classList.remove("pending");
      if (!stale.autoSync) toast("Path request timed out — please try again.", stale.line);
    }, 15000);
    pendingByNonce.set(nonce, { line: anchor || null, autoSync: isAutoSync, timer: timeoutTimer });
    if (!payload || (!payload.merge && !isAutoSync)) {
      // A multi-selection in Path Finder / Connect to Core Nodes sends all its paths in one
      // request, so the other selected pills of that group stay selected.
      const group = anchor && anchor.closest ? anchor.closest("#path-search-status, #connect-node-status") : null;
      document.querySelectorAll(
        ".chat-path-line.active, .path-focus-btn.active, .entity-focus-btn.active, .chat-entity-chip.active, .chat-view-snapshot-card.active"
      ).forEach((l) => {
        if (group && group.contains(l) && l.getAttribute("data-all-paths") !== "true") return;
        l.classList.remove("active");
        if (l.hasAttribute("aria-pressed")) l.setAttribute("aria-pressed", "false");
      });
    }
    if (anchor && !isAutoSync) anchor.classList.add("pending");
    dash.set_props("chat-path-request", {
      data: Object.assign({}, payload, {
        nonce: nonce,
        positions: positions,
        center: { x: (ext.x1 + ext.x2) / 2, y: (ext.y1 + ext.y2) / 2 },
      }),
    });
    return true;
  }
  window.netmedexRequestPath = requestPath;

  // The server's answer: mark the line, zoom to the path, say what was done.
  window.dash_clientside = window.dash_clientside || {};
  window.dash_clientside.chat_path = {
    on_result: function (result) {
      if (!result || result.nonce == null) {
        return window.dash_clientside.no_update;
      }
      const entry = pendingByNonce.get(result.nonce);
      if (!entry) {
        return window.dash_clientside.no_update;
      }
      pendingByNonce.delete(result.nonce);
      if (entry.timer) clearTimeout(entry.timer);
      const line = entry.line;
      if (line) line.classList.remove("pending");
      if (entry.autoSync) {
        return window.dash_clientside.no_update;
      }
      if (result.ok && line) {
        line.classList.add("active");
        if (line.classList.contains("chat-path-line")) revealPathGraph(line);
      }
      toast(result.message || "", line);
      if (result.ok && result.restore_camera && typeof result.restore_camera.zoom === "number") {
        const cam = result.restore_camera;
        setTimeout(function () {
          const cy = netmedexChatGraph();
          if (!cy) return;
          try {
            cy.stop();
            cy.animate({ zoom: cam.zoom, pan: cam.pan, duration: 380, easing: "ease-in-out" });
          } catch (err) { }
        }, 260);
      } else if (result.ok && Array.isArray(result.ids) && !result.keep_context) {
        setTimeout(function () {
          const cy = netmedexBindPathReset();
          if (!cy) return;
          const ids = new Set(result.ids.map(String));
          netmedexFocusCollection(cy, cy.nodes().filter((n) => ids.has(String(n.id()))), 80);
        }, 320);
      }
      return window.dash_clientside.no_update;
    },
  };
})();


// Keep Chat informed of the subnetwork on screen: questions such as
// "請由此圖來討論一下結果" are answered from the nodes the user is looking at.
// visible = nodes not hidden by filters / Isolate; focused = highlighted nodes
// (search, path, selection) when there are any.
(function netmedexTrackVisibleSubnetwork() {
  let timer = null;
  let last = "";
  function exploring() {
    return document.querySelector('#chat-use-graph-network input:checked')?.value === "explore";
  }
  function collectCanvasSubnetwork(cy) {
    const raw = (n) => n.data("raw_node_id");
    const visibleNodes = cy.nodes().filter((n) => !n.isParent() && n.style("display") !== "none" && raw(n) != null);
    const activePaths = Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [];
    const focusedIds = new Set((window._netmedexFocusedNodeIds || []).map(String));
    const nonChatPaths = activePaths.filter(
      (p) => p && p.source !== "chat_entity" && p.source !== "chat_text"
    );
    const dimmingPaths = activePaths.filter((p) => p && p.source !== "chat_entity");
    const isChatEntityOnly =
      activePaths.length > 0 && activePaths.every((p) => p && p.source === "chat_entity");
    const hasNonChatDimming =
      nonChatPaths.length > 0 && !nonChatPaths.every((p) => p && p.keep_context);
    const hasAnyPathDimming =
      dimmingPaths.length > 0 && !dimmingPaths.every((p) => p && p.keep_context);
    const searchInputVal = String(((document.getElementById("graph-node-search") || {}).value) || "").trim();
    const hasSearchSpotlight = searchInputVal.length > 0 && !/^@[a-z]+$/i.test(searchInputVal);
    const unDimmedNodes = visibleNodes.filter((n) => {
      const op = parseFloat(n.style("opacity"));
      return isNaN(op) || op > 0.5;
    });
    const hasOpacityDimming =
      !isChatEntityOnly && unDimmedNodes.length > 0 && unDimmedNodes.length < visibleNodes.length;

    let spotlightNodes = cy.collection();
    if (hasOpacityDimming) {
      spotlightNodes = unDimmedNodes;
    } else if (hasAnyPathDimming || hasSearchSpotlight) {
      spotlightNodes = visibleNodes.filter((n) => focusedIds.has(String(n.id())));
    }
    if (spotlightNodes.length >= visibleNodes.length) {
      spotlightNodes = cy.collection();
    }

    const hasSpotlight = spotlightNodes.length > 0;
    const activeNodes = hasSpotlight ? spotlightNodes : visibleNodes;
    const activeNodeIdSet = new Set(activeNodes.map((n) => String(n.id())));

    const visibleEdgePairs = [];
    const activeEdgePairs = [];
    const seenVisiblePairs = new Set();
    const seenActivePairs = new Set();
    cy.edges().forEach(function (e) {
      if (e.data("is_inferred_gap")) return;
      if (e.style("display") === "none") return;
      const srcNode = e.source();
      const dstNode = e.target();
      const srcRaw = raw(srcNode);
      const dstRaw = raw(dstNode);
      if (srcRaw == null || dstRaw == null) return;
      const s = String(srcRaw);
      const t = String(dstRaw);
      const pk = s < t ? s + "|" + t : t + "|" + s;
      if (!seenVisiblePairs.has(pk)) {
        seenVisiblePairs.add(pk);
        visibleEdgePairs.push([s, t]);
      }
      if (!hasSpotlight) {
        if (!seenActivePairs.has(pk)) {
          seenActivePairs.add(pk);
          activeEdgePairs.push([s, t]);
        }
      } else if (
        activeNodeIdSet.has(String(srcNode.id())) &&
        activeNodeIdSet.has(String(dstNode.id()))
      ) {
        const op = parseFloat(e.style("opacity"));
        if (isNaN(op) || op > 0.25) {
          if (!seenActivePairs.has(pk)) {
            seenActivePairs.add(pk);
            activeEdgePairs.push([s, t]);
          }
        }
      }
    });

    return {
      visibleNodes,
      activeNodes,
      spotlightNodes,
      hasSpotlight,
      hasNonChatDimming,
      hasAnyPathDimming,
      nonChatPaths,
      dimmingPaths,
      visibleEdgePairs,
      activeEdgePairs,
      focusedIds,
    };
  }
  function updateComposerModeUI(cy, sub) {
    const checked = document.querySelector('#chat-use-graph-network input:checked')?.value || "focused";
    const input = document.getElementById("chat-input-box");
    if (input) {
      const placeholder =
        checked === "explore"
          ? "Ask NEXIA about the visible graph & selected paths…"
          : checked === "discovery"
            ? "Ask NEXIA about this candidate path…"
            : "Ask NEXIA about the literature scope…";
      if (input.placeholder !== placeholder) input.placeholder = placeholder;
    }
    const countEl = document.getElementById("nexia-explore-view-count");
    if (countEl) {
      if (!cy) {
        countEl.textContent = "";
      } else {
        const info = sub || collectCanvasSubnetwork(cy);
        const visibleCount = info.visibleNodes.length;
        if (!visibleCount) {
          countEl.textContent = "";
        } else {
          const parts = [];
          if (info.hasSpotlight) {
            parts.push(info.spotlightNodes.length + " focused / " + visibleCount + " visible");
          } else {
            parts.push(visibleCount + " node" + (visibleCount === 1 ? "" : "s"));
          }
          const pathCount = info.nonChatPaths.filter(
            (p) => (info.hasNonChatDimming || p.is_bridge_addition) && Array.isArray(p.raw) && p.raw.length >= 2
          ).length;
          if (pathCount > 0) {
            parts.push(pathCount + " path" + (pathCount === 1 ? "" : "s"));
          }
          countEl.textContent = parts.join(" · ");
        }
      }
    }
  }
  function publish() {
    const cy = netmedexChatGraph();
    const dash = window.dash_clientside;
    if (!cy) {
      updateComposerModeUI(null, null);
      return;
    }
    const sub = collectCanvasSubnetwork(cy);
    updateComposerModeUI(cy, sub);
    if (!dash || typeof dash.set_props !== "function") return;
    const raw = (n) => n.data("raw_node_id");
    const visible = sub.visibleNodes;
    const selected = cy.nodes(":selected").filter((n) => !n.isParent());
    const spotlight = sub.spotlightNodes;
    const spotlightPaths = sub.hasAnyPathDimming
      ? sub.dimmingPaths
          .map((p) => (Array.isArray(p.names) && p.names.length >= 2 ? p.names.map(String) : null))
          .filter(Boolean)
          .slice(0, 15)
      : [];
    // Path Finder paths with graph node ids, so Chat can read each hop's evidence
    // (docs/DESIGN_PATHS_TO_NEXIA_ZH.md). Same filter as non-chat spotlight_paths.
    const allSelectedPaths = sub.nonChatPaths.length
      ? sub.nonChatPaths
          .filter((p) => sub.hasNonChatDimming || p.is_bridge_addition)
          .filter((p) => Array.isArray(p.raw) && p.raw.length >= 2)
          .slice(0, 10)
          .map((p) => ({
            raw: p.raw.map(String),
            names: Array.isArray(p.names) ? p.names.map(String) : [],
            source: String(p.source || ""),
          }))
      : [];
    const pathsKey = allSelectedPaths.map((p) => p.raw.join(">")).join("|");
    if (window._netmedexSelectedPathsMutedKey && window._netmedexSelectedPathsMutedKey !== pathsKey) {
      window._netmedexSelectedPathsMutedKey = null;  // new paths on screen: un-mute
    }
    const pathsMuted = !!pathsKey && window._netmedexSelectedPathsMutedKey === pathsKey;
    const selectedPaths = pathsMuted ? [] : allSelectedPaths;
    netmedexRenderSelectedPathsHint(exploring() ? allSelectedPaths.length : 0, pathsMuted, pathsKey);
    let focused = visible.filter((n) => sub.focusedIds.has(String(n.id())));
    if (selected.length) focused = focused.union(selected);
    if (focused.length >= visible.length) focused = cy.collection();
    const data = {
      visible: visible.map(raw),
      selected: selected.map(raw),
      spotlight: spotlight.map(raw),
      spotlight_paths: spotlightPaths,
      selected_paths: selectedPaths,
      active_edge_pairs: sub.activeEdgePairs,
      focused: focused.map(raw),
    };
    const key =
      data.visible.length +
      "|" +
      data.selected.join(",") +
      "|" +
      data.spotlight.join(",") +
      "|" +
      data.focused.join(",") +
      "|" +
      data.active_edge_pairs.length +
      "|" +
      data.visible.slice(0, 50).join(",") +
      "|" +
      (pathsMuted ? "muted:" : "") +
      pathsKey;
    if (key === last) return;
    last = key;
    window._netmedexVisibleSubnetwork = data;  // for debugging
    dash.set_props("chat-visible-subnetwork", { data: data });
  }
  // "NEXIA will use N highlighted paths" above the chat input; x skips them for the
  // next message (re-enabled after sending, or when the paths on screen change).
  function netmedexRenderSelectedPathsHint(count, muted, pathsKey) {
    const box = document.getElementById("chat-input-box");
    const targets = [
      { area: box ? box.closest(".chat-input-area") : null, id: "chat-selected-paths-hint" },
    ];
    for (const target of targets) {
      const area = target.area;
      if (!area) continue;
      let hint = document.getElementById(target.id);
      if (!count || muted) {
        if (hint) hint.remove();
        continue;
      }
      if (!hint) {
        hint = document.createElement("div");
        hint.id = target.id;
        hint.className = "chat-selected-paths-hint small";
        area.insertBefore(hint, area.firstChild);
      }
      hint.textContent = "";
      const icon = document.createElement("i");
      icon.className = "bi bi-signpost-split me-1";
      const label = document.createElement("span");
      label.textContent =
        "NEXIA will use the " + count + " highlighted path" + (count === 1 ? "" : "s") + " on screen";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "chat-selected-paths-hint-close";
      close.title = "Don't use these paths for the next message";
      close.setAttribute("aria-label", close.title);
      close.textContent = "\u00d7";
      close.addEventListener("click", function () {
        window._netmedexSelectedPathsMutedKey = pathsKey;
        publish();
      });
      hint.appendChild(icon);
      hint.appendChild(label);
      hint.appendChild(close);
    }
  }
  function unmuteSelectedPathsAfterSend() {
    if (!window._netmedexSelectedPathsMutedKey) return;
    // The send callback reads the store first; re-enable for the following message.
    setTimeout(function () {
      window._netmedexSelectedPathsMutedKey = null;
      publish();
    }, 1500);
  }
  document.addEventListener("click", function (ev) {
    const t = ev.target;
    if (t && t.closest && t.closest("#chat-send-btn")) unmuteSelectedPathsAfterSend();
  }, true);
  document.addEventListener("keydown", function (ev) {
    const t = ev.target;
    if (ev.key === "Enter" && !ev.shiftKey && t && (t.id === "chat-input-box")) {
      unmuteSelectedPathsAfterSend();
    }
  }, true);
  window.netmedexPublishVisibleSubnetworkNow = publish;
  window.netmedexPublishVisibleSubnetwork = function () {
    clearTimeout(timer);
    timer = setTimeout(publish, 400);
  };
  function captureGraphViewSnapshot(cy) {
    if (!cy) return null;
    const sub = collectCanvasSubnetwork(cy);
    if (!sub.visibleNodes.length) return null;
    const positions = {};
    const visibleRawIds = [];
    sub.visibleNodes.forEach(function (n) {
      const raw = String(n.data("raw_node_id"));
      visibleRawIds.push(raw);
      positions[raw] = n.position();
    });
    const activeRawIds = [];
    sub.activeNodes.forEach(function (n) {
      activeRawIds.push(String(n.data("raw_node_id")));
    });
    const exportFull = !sub.hasSpotlight;
    let thumbnail = null;
    try {
      thumbnail = cy.jpg({ full: exportFull, maxWidth: 360, maxHeight: 240, bg: "#f8fafc", quality: 0.82, output: "base64uri" });
    } catch (err) {
      try {
        thumbnail = cy.png({ full: exportFull, maxWidth: 360, maxHeight: 240, bg: "#f8fafc", output: "base64uri" });
      } catch (err2) {
        thumbnail = null;
      }
    }
    return {
      thumbnail: thumbnail,
      state: {
        selected_raw_ids: cy.nodes(":selected").map(n => String(n.data("raw_node_id"))),
        visible_raw_ids: visibleRawIds,
        visible_edge_pairs: sub.visibleEdgePairs,
        active_raw_ids: activeRawIds,
        active_edge_pairs: sub.activeEdgePairs,
        is_spotlight: sub.hasSpotlight,
        total_node_count: visibleRawIds.length,
        total_edge_count: sub.visibleEdgePairs.length,
        positions: positions,
        highlights: Array.isArray(window._netmedexActivePaths) ? window._netmedexActivePaths : [],
        zoom: cy.zoom(),
        pan: { x: cy.pan("x"), y: cy.pan("y") },
        node_count: activeRawIds.length,
        edge_count: sub.activeEdgePairs.length,
      },
    };
  }
  document.addEventListener(
    "click",
    function (e) {
      if (e.target && e.target.closest("#synthesize-from-view-btn, #chat-send-btn, .suggested-question-btn, #analyze-selection-btn")) {
        publish();
        const cy = netmedexChatGraph();
        const dash = window.dash_clientside;
        const includeView = exploring() || e.target.closest("#synthesize-from-view-btn, #analyze-selection-btn");
        const snap = includeView ? captureGraphViewSnapshot(cy) : null;
        if (dash && typeof dash.set_props === "function") {
          dash.set_props("pending-view-snapshot", { data: snap });
        }
      }
    },
    true
  );
  document.addEventListener("change", (event) => {
    if (event.target.closest("#chat-use-graph-network")) {
      requestAnimationFrame(() => {
        updateComposerModeUI(netmedexChatGraph(), null);
        publish();
      });
    }
  });
  requestAnimationFrame(() => updateComposerModeUI(netmedexChatGraph(), null));
  // Events alone missed some rebuilds (the view switch replaced 27 nodes by
  // 443 without a later publish), so the view is also checked every 1.5 s;
  // publish() only sends when something changed.
  setInterval(publish, 1500);
})();


// Before the first question about a network, the chat window asks whether to
// answer from the network on screen (and its PubMed abstracts) or to take
// another question. Nothing is analysed until the user chooses.
(function netmedexChatStartChoice() {
  const TEXT = {
    "Traditional Chinese": {
      ask: (n, e, f) => `要用目前畫面上的網路（${n} 個節點、${e} 條邊${f ? `，其中標示 ${f} 個` : ""}）及相關的 PubMed 摘要來回答嗎？`,
      analyze: "分析目前的網路", other: "我要問別的問題",
      question: "請根據目前畫面上的網路及相關的 PubMed 摘要，討論主要的發現與機制。",
    },
    Japanese: {
      ask: (n, e, f) => `現在表示中のネットワーク（ノード ${n}、エッジ ${e}${f ? `、うち強調 ${f}` : ""}）と関連する PubMed 抄録に基づいて回答しますか？`,
      analyze: "このネットワークを分析", other: "別の質問をする",
      question: "現在表示中のネットワークと関連する PubMed 抄録に基づいて、主な知見とメカニズムを考察してください。",
    },
    Korean: {
      ask: (n, e, f) => `현재 화면의 네트워크(노드 ${n}개, 엣지 ${e}개${f ? `, 강조 ${f}개` : ""})와 관련 PubMed 초록을 바탕으로 답변할까요?`,
      analyze: "현재 네트워크 분석", other: "다른 질문하기",
      question: "현재 화면의 네트워크와 관련 PubMed 초록을 바탕으로 주요 발견과 기전을 논의해 주세요.",
    },
    English: {
      ask: (n, e, f) => `Answer from the network on screen (${n} nodes, ${e} edges${f ? `, ${f} highlighted` : ""}) and its PubMed abstracts?`,
      analyze: "Analyze this network", other: "Ask something else",
      question: "Discuss the main findings and mechanisms in the network on screen, using its PubMed abstracts.",
    },
  };
  function language() {
    const q = document.getElementById("nexia-original-text")?.textContent ||
      document.getElementById("data-input")?.value || "";
    if (/[\u3040-\u30ff]/.test(q)) return "Japanese";
    if (/[\uac00-\ud7af]/.test(q)) return "Korean";
    if (/[\u3400-\u9fff]/.test(q)) return "Traditional Chinese";
    return "English";
  }
  const handled = new Set();  // networks the user already answered for
  function networkKey() { return window.nexiaSession; }
  function update() {
    const card = document.getElementById("chat-start-choice");
    const dialog = document.getElementById("chat-modal");
    const cy = typeof netmedexChatGraph === "function" ? netmedexChatGraph() : null;
    if (!card || !dialog) return;
    const open = dialog.style.display && dialog.style.display !== "none";
    const asked = document.querySelectorAll("#chat-messages .chat-message-user").length > 0;
    const responding = document.getElementById("nexia-thinking-indicator")?.classList.contains("is-active");
    const show = Boolean(open && !responding && cy && cy.nodes().length && !asked && !handled.has(networkKey(cy)));
    card.classList.toggle("show", show);
    if (!show) return;
    const t = TEXT[language()];
    const visible = cy.nodes().filter((n) => !n.isParent() && n.style("display") !== "none");
    const edges = cy.edges().filter((e) => !e.data("is_inferred_gap") && e.style("display") !== "none");
    const focused = ((window._netmedexVisibleSubnetwork || {}).focused || []).length;
    document.getElementById("chat-start-choice-text").textContent = t.ask(visible.length, edges.length, focused);
    document.getElementById("chat-start-analyze-label").textContent = t.analyze;
    document.getElementById("chat-start-other-label").textContent = t.other;
  }
  setInterval(update, 1000);

  document.addEventListener("click", function (e) {
    const analyze = e.target.closest("#chat-start-analyze");
    const other = e.target.closest("#chat-start-other");
    if (!analyze && !other) return;
    const cy = netmedexChatGraph();
    if (cy) handled.add(networkKey(cy));
    document.getElementById("chat-start-choice").classList.remove("show");
    if (other) {
      const input = document.getElementById("chat-input-box");
      if (input) input.focus();
      return;
    }
    document.getElementById("synthesize-from-view-btn")?.click();
  });
})();

/**
 * Decorate Chat "Highlight Entity in Network" pills so users can tell at a glance
 * which mentioned entities are already on the current Focus canvas vs. in the full KG
 * (dashed violet "+ Entity (+KG)" pills), and offer a one-click "Add all (N) to canvas"
 * button whenever >= 2 entities in a message are off-canvas.
 */
(function netmedexInitChatEntityPillDecorator() {
  let scheduled = false;
  let initialSeeded = false;
  let lastCy = null;
  let lastFirstMsgKey = null;
  const autoSyncedKeys = new Set();

  function getRowMsgKey(row, pills) {
    const msgContainer = row.closest(".chat-message-assistant, .message-card, .card");
    const copyBtn = msgContainer?.querySelector("[id^='copy-text-']")
      || msgContainer?.parentElement?.querySelector("[id^='copy-text-']")
      || row.parentElement?.querySelector("[id^='copy-text-']");
    if (copyBtn && copyBtn.id) {
      return copyBtn.id.replace(/-modal$/, "");
    }
    return "row:" + Array.from(pills).map(function (b) { return (b.getAttribute("data-entity") || "").trim().toLowerCase(); }).join("|");
  }

  function getActiveCy() {
    const el = document.getElementById("cytoscape-graph");
    if (el && el._cyreg && el._cyreg.cy) return el._cyreg.cy;
    return null;
  }

  function decorateRow(row, cy, allowAutoSync) {
    const pills = row.querySelectorAll(".entity-focus-btn[data-entity]");
    if (!pills.length) return;
    const offCanvasNames = [];
    const seenOff = new Set();

    pills.forEach(function (btn) {
      const ent = (btn.getAttribute("data-entity") || "").trim();
      if (!ent) return;
      let onCanvas = false;
      if (cy && typeof netmedexFindByName === "function") {
        const matches = netmedexFindByName(cy, ent);
        if (matches && matches.length > 0) {
          onCanvas = matches.some(function (n) {
            return n.style("display") !== "none" && !n.hasClass("filtered-hidden");
          });
        }
      }
      const icon = btn.querySelector("i");
      const existingTag = btn.querySelector(".kg-pill-tag");

      if (!onCanvas) {
        if (!btn.classList.contains("is-off-canvas")) {
          btn.classList.add("is-off-canvas");
        }
        if (icon && !icon.classList.contains("bi-plus-circle")) {
          icon.className = "bi bi-plus-circle me-1";
        }
        if (!existingTag) {
          const tag = document.createElement("span");
          tag.className = "kg-pill-tag ms-1";
          tag.textContent = "(+KG)";
          btn.appendChild(tag);
        }
        btn.title = "Not yet in current Focus view — click to add '" + ent + "' from the full KG into this network";
        const lowEnt = ent.toLowerCase();
        if (!seenOff.has(lowEnt)) {
          seenOff.add(lowEnt);
          offCanvasNames.push(ent);
        }
      } else {
        if (btn.classList.contains("is-off-canvas")) {
          btn.classList.remove("is-off-canvas");
        }
        if (icon && !icon.classList.contains("bi-geo-alt-fill")) {
          icon.className = "bi bi-geo-alt-fill me-1 text-primary";
        }
        if (existingTag) {
          existingTag.remove();
        }
        btn.title = "Locate and focus on '" + ent + "' in the network view";
      }
    });

    const existingSyncBtn = row.querySelector(".js-sync-chat-entities-btn");
    if (offCanvasNames.length >= 2) {
      const payload = JSON.stringify(offCanvasNames);
      const labelHtml = '<i class="bi bi-diagram-3 me-1"></i>Add all (' + offCanvasNames.length + ') to canvas';
      const titleText = "Add all " + offCanvasNames.length + " off-canvas entities (" + offCanvasNames.join(", ") + ") from the full KG into the current network";
      if (existingSyncBtn) {
        if (existingSyncBtn.getAttribute("data-sync-entities") !== payload) {
          existingSyncBtn.setAttribute("data-sync-entities", payload);
          existingSyncBtn.innerHTML = labelHtml;
          existingSyncBtn.title = titleText;
        }
      } else {
        const syncBtn = document.createElement("button");
        syncBtn.type = "button";
        syncBtn.className = "btn btn-sm me-1 mb-1 px-2 py-0 rounded-pill js-sync-chat-entities-btn";
        syncBtn.setAttribute("data-sync-entities", payload);
        syncBtn.title = titleText;
        syncBtn.innerHTML = labelHtml;
        row.appendChild(syncBtn);
      }
    } else if (existingSyncBtn) {
      existingSyncBtn.remove();
    }

    const msgKey = getRowMsgKey(row, pills);
    // A reply answered from the current view ("Use current view") keeps the
    // canvas as the user curated it: off-canvas entities stay one click away
    // (pills and "Add all") but are not added automatically.
    if (!allowAutoSync || row.getAttribute("data-view-scoped") === "true") {
      autoSyncedKeys.add(msgKey);
      return;
    }
    if (
      offCanvasNames.length > 0 &&
      !autoSyncedKeys.has(msgKey) &&
      typeof window.netmedexRequestPath === "function"
    ) {
      autoSyncedKeys.add(msgKey);
      const batch = offCanvasNames.slice(0, 10);
      setTimeout(function () {
        const btnRef = row.querySelector(".js-sync-chat-entities-btn") || pills[0] || null;
        window.netmedexRequestPath(
          { names: batch, merge: true, no_spotlight: true, entity_sync: true, auto_sync: true },
          btnRef
        );
      }, 120);
    }
  }

  function decorateAll() {
    scheduled = false;
    const cy = getActiveCy();
    if (!cy || cy.nodes().length === 0) return;

    const containers = [
      document.getElementById("chat-messages"),
    ].filter(Boolean);

    const seenRows = new Set();
    containers.forEach(function (container) {
      container.querySelectorAll(".entity-focus-btn[data-entity]").forEach(function (btn) {
        if (btn.parentElement) seenRows.add(btn.parentElement);
      });
    });

    const rows = Array.from(seenRows);
    const firstKey = rows.length
      ? getRowMsgKey(rows[0], rows[0].querySelectorAll(".entity-focus-btn[data-entity]"))
      : null;
    if (
      cy !== lastCy ||
      rows.length === 0 ||
      (lastFirstMsgKey !== null && firstKey !== lastFirstMsgKey)
    ) {
      initialSeeded = false;
      autoSyncedKeys.clear();
    }

    const allowAutoSync = initialSeeded;
    rows.forEach(function (row) {
      decorateRow(row, cy, allowAutoSync);
    });
    if (!initialSeeded) {
      initialSeeded = true;
    }
    lastCy = cy;
    lastFirstMsgKey = firstKey;
  }

  function scheduleDecorate() {
    if (scheduled) return;
    scheduled = true;
    window.requestAnimationFrame(decorateAll);
  }

  window.netmedexDecorateChatEntityPills = scheduleDecorate;

  function attachObservers() {
    ["chat-messages"].forEach(function (id) {
      const el = document.getElementById(id);
      if (!el || el._entityPillObserverAttached) return;
      el._entityPillObserverAttached = true;
      const obs = new MutationObserver(function (mutations) {
        const hasExternalAdd = mutations.some(function (m) {
          return Array.from(m.addedNodes || []).some(function (n) {
            if (n.nodeType !== 1) return false;
            return !n.classList.contains("kg-pill-tag") && !n.classList.contains("js-sync-chat-entities-btn");
          });
        });
        if (hasExternalAdd) scheduleDecorate();
      });
      obs.observe(el, { childList: true, subtree: true });
    });
    scheduleDecorate();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attachObservers);
  } else {
    attachObservers();
  }
  setTimeout(attachObservers, 1000);
  setInterval(attachObservers, 4000);
})();

// Study-type badges in chat replies are "#study-..." Markdown links (chat_layout.study_badges):
// they show their tooltip on hover but must not navigate or open a tab when clicked.
document.addEventListener("click", function (e) {
  const badge = e.target && e.target.closest && e.target.closest('a[href^="#study-"]');
  if (badge) {
    e.preventDefault();
    e.stopPropagation();
  }
}, true);

// Inline entity chips + network-to-chat highlight.
// - In assistant replies, the first mention of each entity that is a node on the current
//   network becomes a chip: hover marks the node, click focuses it (netmedexFocusEntity).
// - Tapping a node on the network highlights the reply sentences that mention it and
//   scrolls the chat to the latest one; tapping the background clears it.
// Only text nodes are wrapped; links, code, headings and labels are left alone.
(function netmedexChatEntityChips() {
  const GENERIC = new Set([
    "human", "humans", "patient", "patients", "cell", "cells", "mice", "mouse", "rats", "rat", "study", "studies",
    "disease", "diseases", "treatment", "therapy", "population", "populations", "frequency", "localization",
    "retention", "expression", "level", "levels", "risk", "effect", "effects", "role", "function", "mechanism",
    "pathway", "outcome", "outcomes", "review", "infection", "remission", "diet", "lipid", "protein", "gene",
    "genes", "mutation", "mutations", "cancer", "tumor", "tumour", "children", "adults", "women", "men",
  ]);
  const SKIP = "a, code, pre, h1, h2, h3, h4, summary, .chat-entity-chip, .chat-path-line, .answer-summary-label, .answer-layer-title";
  let index = null;   // {sig, regex, byName}

  function graph() {
    return typeof netmedexChatGraph === "function" ? netmedexChatGraph() : null;
  }

  function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }

  function buildIndex(cy) {
    const nodes = cy.nodes().filter((n) => !n.isParent() && n.style("display") !== "none");
    const sig = nodes.length + ":" + (nodes.length ? nodes[0].id() + nodes[nodes.length - 1].id() : "");
    if (index && index.sig === sig) return index;
    const byName = new Map();
    nodes.forEach(function (n) {
      const name = String(n.data("name") || n.data("label") || "").trim();
      const low = name.toLowerCase();
      if (name.length < 3 || name.length > 60 || GENERIC.has(low) || /^\d+$/.test(name)) return;
      if (!byName.has(low)) byName.set(low, n.id());
    });
    const names = Array.from(byName.keys()).sort((a, b) => b.length - a.length).slice(0, 4000);
    index = {
      sig: sig, byName: byName,
      regex: names.length ? new RegExp("(?<![\\p{L}\\p{N}])(" + names.map(escapeRe).join("|") + ")(?![\\p{L}\\p{N}])", "giu") : null,
    };
    return index;
  }

  function wrapMessage(root, idx) {
    const seen = new Set();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (t) {
        if (!t.nodeValue || t.nodeValue.trim().length < 3) return NodeFilter.FILTER_REJECT;
        return t.parentElement && t.parentElement.closest(SKIP) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
      },
    });
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode);
    texts.forEach(function (t) {
      const text = t.nodeValue;
      idx.regex.lastIndex = 0;
      let m, last = 0, frag = null;
      while ((m = idx.regex.exec(text))) {
        const low = m[1].toLowerCase();
        if (seen.has(low)) continue;
        seen.add(low);
        frag = frag || document.createDocumentFragment();
        frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        const chip = document.createElement("span");
        chip.className = "chat-entity-chip";
        chip.textContent = m[1];
        chip.setAttribute("data-entity", m[1]);
        chip.setAttribute("data-node-id", idx.byName.get(low));
        chip.title = "Click to focus '" + m[1] + "' on the network";
        frag.appendChild(chip);
        last = m.index + m[1].length;
      }
      if (frag) {
        frag.appendChild(document.createTextNode(text.slice(last)));
        t.parentNode.replaceChild(frag, t);
      }
    });
  }

  function decorate() {
    const cy = graph();
    if (!cy || !cy.nodes().length) return;
    const idx = buildIndex(cy);
    if (!idx.regex) return;
    document.querySelectorAll("#chat-messages .chat-message-assistant .message-bubble")
      .forEach(function (bubble) {
        // dcc.Markdown renders asynchronously: only mark a block once it has text.
        bubble.querySelectorAll(".message-text").forEach(function (root) {
          if (root.dataset.chipSig === idx.sig || !(root.textContent || "").trim()) return;
          root.dataset.chipSig = idx.sig;
          wrapMessage(root, idx);
        });
      });
  }

  let timer = null;
  function schedule() { clearTimeout(timer); timer = setTimeout(decorate, 300); }

  // Hover marks the node on the network (bypass style, removed on leave).
  document.addEventListener("mouseover", function (e) {
    const chip = e.target.closest && e.target.closest(".chat-entity-chip");
    const cy = chip && graph();
    if (!cy) return;
    const node = cy.getElementById(chip.getAttribute("data-node-id"));
    if (node && node.length) node.style({ "overlay-color": "#f59e0b", "overlay-opacity": 0.35, "overlay-padding": 6 });
  });
  document.addEventListener("mouseout", function (e) {
    const chip = e.target.closest && e.target.closest(".chat-entity-chip");
    const cy = chip && graph();
    if (!cy) return;
    const node = cy.getElementById(chip.getAttribute("data-node-id"));
    if (node && node.length) node.removeStyle("overlay-color overlay-opacity overlay-padding");
  });
  // Capture phase: a chip inside a clickable path line focuses the path, not just one entity.
  document.addEventListener("click", function (e) {
    const chip = e.target.closest && e.target.closest(".chat-entity-chip");
    if (!chip || chip.closest(".chat-path-line")) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (typeof netmedexFocusEntity === "function") netmedexFocusEntity(chip);
  }, true);

  // Network -> chat: highlight the reply sentences that mention the tapped node.
  function clearHits() {
    document.querySelectorAll(".chat-mention-hit").forEach((el) => el.classList.remove("chat-mention-hit"));
  }
  function showMentions(node) {
    clearHits();
    const id = node.id();
    const name = String(node.data("name") || node.data("label") || "").trim().toLowerCase();
    if (name.length < 3) return;
    const hits = [];
    document.querySelectorAll("#chat-messages .chat-message-assistant .message-text")
      .forEach(function (root) {
        root.querySelectorAll("li, p, td").forEach(function (block) {
          if (block.querySelector("li, p")) return;  // innermost blocks only
          const chipHit = block.querySelector('.chat-entity-chip[data-node-id="' + CSS.escape(id) + '"]');
          if (chipHit || (block.textContent || "").toLowerCase().includes(name)) hits.push(block);
        });
      });
    hits.forEach((b) => b.classList.add("chat-mention-hit"));
    const last = hits[hits.length - 1];
    if (last && last.offsetParent !== null) last.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  function bindGraph() {
    const cy = graph();
    if (!cy || cy._chatMentionsBound) return;
    cy._chatMentionsBound = true;
    cy.on("tap", "node", (evt) => showMentions(evt.target));
    cy.on("tap", function (evt) { if (evt.target === cy) clearHits(); });
    index = null;
    schedule();
  }

  function attach() {
    ["chat-messages"].forEach(function (id) {
      const el = document.getElementById(id);
      if (!el || el._chipObserver) return;
      el._chipObserver = new MutationObserver(function (muts) {
        const external = muts.some((m) => Array.from(m.addedNodes || []).some(
          (n) => n.nodeType === 1 && !n.classList.contains("chat-entity-chip")));
        if (external) schedule();
      });
      el._chipObserver.observe(el, { childList: true, subtree: true });
    });
    bindGraph();
    schedule();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", attach);
  else attach();
  setInterval(attach, 3000);  // chat panel / network may mount later or be rebuilt
})();

// Right-click context menu on Graph panel nodes: Expand neighbors, Path Finder A/B, Highlight, Inspect.
(function netmedexBindNodeContextMenu() {
  let menuEl = null;

  function ensureMenu() {
    if (menuEl && document.body.contains(menuEl)) return menuEl;
    menuEl = document.createElement("div");
    menuEl.id = "netmedex-node-ctx-menu";
    menuEl.className = "netmedex-ctx-menu is-hidden";
    menuEl.setAttribute("role", "menu");
    document.body.appendChild(menuEl);
    return menuEl;
  }

  function hideMenu() {
    if (menuEl) menuEl.classList.add("is-hidden");
  }

  document.addEventListener("click", function (evt) {
    if (menuEl && !evt.target.closest("#netmedex-node-ctx-menu")) hideMenu();
  });
  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") hideMenu();
  });

  function selectNodeForDash(cy, node) {
    const data = node.data() || {};
    cy.nodes().unselect();
    node.select();
    const dash = window.dash_clientside;
    if (dash && typeof dash.set_props === "function") {
      dash.set_props("cy", { tapNode: { data: Object.assign({}, data) } });
    }
  }

  function openMenu(cy, node, origEvent) {
    const menu = ensureMenu();
    menu.textContent = "";
    const data = node.data() || {};
    const label = String(data.name || data.label || node.id());
    const rawId = String(data.raw_node_id || data.id || node.id());

    const title = document.createElement("div");
    title.className = "netmedex-ctx-title";
    title.textContent = label;
    menu.appendChild(title);

    const addItem = (iconClass, text, onClick) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "netmedex-ctx-item";
      const icon = document.createElement("i");
      icon.className = `bi ${iconClass} me-2`;
      btn.appendChild(icon);
      btn.appendChild(document.createTextNode(text));
      btn.addEventListener("click", function () {
        hideMenu();
        onClick();
      });
      menu.appendChild(btn);
    };

    addItem("bi-arrows-angle-expand", "Expand neighbors (+1 hop)", function () {
      selectNodeForDash(cy, node);
      setTimeout(function () {
        const expandBtn = document.getElementById("expand-node-btn");
        if (expandBtn) expandBtn.click();
      }, 60);
    });

    addItem("bi-crosshair", "Highlight node & neighbors", function () {
      const nbs = node.neighborhood("node:visible");
      const focus = node.union(nbs).union(node.connectedEdges(":visible"));
      cy.elements().removeClass("dimmed");
      cy.elements().difference(focus).addClass("dimmed");
      try {
        cy.fit(focus, 80);
        if (cy.zoom() > 1.7) { cy.zoom(1.7); cy.center(focus); }
      } catch (e) {}
    });

    addItem("bi-box-arrow-in-right", "Set as Start A (Path Finder)", function () {
      const dash = window.dash_clientside;
      if (dash && typeof dash.set_props === "function") {
        dash.set_props("path-source-select", { value: rawId });
      }
    });

    addItem("bi-box-arrow-right", "Set as End B (Path Finder)", function () {
      const dash = window.dash_clientside;
      if (dash && typeof dash.set_props === "function") {
        dash.set_props("path-target-select", { value: rawId });
      }
    });

    addItem("bi-info-circle", "Inspect node", function () {
      selectNodeForDash(cy, node);
    });

    const x = Math.min(window.innerWidth - 230, (origEvent ? origEvent.clientX : 120));
    const y = Math.min(window.innerHeight - 230, (origEvent ? origEvent.clientY : 120));
    menu.style.left = Math.max(8, x) + "px";
    menu.style.top = Math.max(8, y) + "px";
    menu.classList.remove("is-hidden");
  }

  function bind() {
    const cy = typeof netmedexChatGraph === "function" ? netmedexChatGraph() : null;
    if (!cy || cy._netmedexCtxMenuBound) return;
    cy._netmedexCtxMenuBound = true;
    cy.on("cxttap", "node", function (evt) {
      if (evt.target && evt.target.isParent && evt.target.isParent()) return;
      if (evt.originalEvent && typeof evt.originalEvent.preventDefault === "function") {
        evt.originalEvent.preventDefault();
      }
      openMenu(cy, evt.target, evt.originalEvent);
    });
    cy.on("tap pan zoom", hideMenu);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
  setInterval(bind, 2500);
})();
