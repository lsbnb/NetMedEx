from __future__ import annotations

import dash
import dash_bootstrap_components as dbc
import dash_cytoscape as cyto
from dash import dcc, html

from webapp.components.graph_info import graph_info
from webapp.utils import CYTO_STYLESHEET, cy_container_visibility

# Camera menu over the canvas: saves the network as drawn (current layout,
# filters, highlights) as an image. Handled client-side in
# clientside_scripts_v10.js (netmedexSaveGraphImage).
snapshot_menu = dbc.DropdownMenu(
    [
        dbc.DropdownMenuItem(
            [html.I(className="bi bi-image me-2"), "PNG · whole network (high resolution)"],
            id="snapshot-png-full",
        ),
        dbc.DropdownMenuItem(
            [html.I(className="bi bi-aspect-ratio me-2"), "PNG · current view only"],
            id="snapshot-png-view",
        ),
        dbc.DropdownMenuItem(
            [html.I(className="bi bi-square me-2"), "PNG · transparent background"],
            id="snapshot-png-transparent",
        ),
        dbc.DropdownMenuItem(
            [html.I(className="bi bi-file-earmark-image me-2"), "JPG · whole network"],
            id="snapshot-jpg-full",
        ),
    ],
    label=html.Span(html.I(className="bi bi-camera-fill"), title="Save the network as an image"),
    id="graph-snapshot-menu",
    align_end=True,
    size="sm",
    color="light",
    className="graph-snapshot-menu",
    toggle_class_name="graph-snapshot-toggle",
)

graph = html.Div(
    [
        html.Div(
            [
                dbc.Button(
                    html.I(className="bi bi-layout-sidebar"),
                    id="sidebar-toggle-btn",
                    color="light",
                    size="sm",
                    className="me-3 flex-shrink-0",
                    title="Toggle sidebar",
                ),
                html.A(
                    html.Img(src=dash.get_asset_url("NetMedEx.png"), height="40px"),
                    href="https://github.com/lsbnb",
                    target="_blank",
                ),
                dbc.Badge(
                    "V2.1",
                    color="primary",
                    pill=True,
                    className="ms-2 align-self-center flex-shrink-0",
                    style={"fontSize": "0.75rem", "letterSpacing": "0.05em"},
                    title="NetMedEx V2.1 — Cached Semantic KG, Evidence Consensus & Curated-View Synthesis",
                ),
                html.Span(
                    "💡 Tip: Hold Shift + Left Click and drag to select a subnetwork",
                    className="ms-3 align-self-center text-secondary fst-italic graph-top-bar-tip",
                    style={"fontSize": "0.9rem"},
                ),
                dbc.Button(
                    [
                        html.I(className="bi bi-stars me-1"),
                        "Synthesize Answer from View",
                    ],
                    id="synthesize-from-view-btn",
                    color="primary",
                    outline=False,
                    size="sm",
                    className="ms-auto me-2 flex-shrink-0 shadow-sm",
                    title="Use your currently curated/visible subnetwork + original research question to synthesize a focused AI answer",
                ),
            ],
            className="graph-top-bar d-flex flex-row align-items-center py-2",
            id="graph-top-bar",
        ),
        html.Div(
            [
                html.I(className="bi bi-diagram-3"),
                html.H4("No network loaded"),
                html.P(
                    "Run a search or upload a file from the Search panel to generate a knowledge graph.",
                    className="text-muted",
                ),
            ],
            id="graph-empty-state",
        ),
        html.Div(id="sidebar-init", style={"display": "none"}),
        html.Div(
            [
                graph_info,
                # Spinner that activates when cy.elements is being updated.
                # Placed as a sibling (not a wrapper) so Cytoscape's flex height
                # is never disrupted.
                dcc.Loading(
                    id="cy-loading",
                    type="circle",
                    color="#0d6efd",
                    target_components={"cy": "elements"},
                    overlay_style={
                        "position": "absolute",
                        "top": "50%",
                        "left": "50%",
                        "transform": "translate(-50%, -50%)",
                        "zIndex": 20,
                        "pointerEvents": "none",
                    },
                    style={"display": "none"},
                ),
                html.Div(
                    id="cytoscape-graph",
                    className="flex-grow-1 position-relative",
                    children=[
                        cyto.Cytoscape(
                            id="cy",
                            elements=[],
                            style={"width": "100%", "height": "100%"},
                            stylesheet=CYTO_STYLESHEET,
                            boxSelectionEnabled=True,
                            # Adding or removing elements (Expand, Undo, chat and
                            # bridge paths) must not re-run the whole-graph layout;
                            # a layout runs only when a callback sends a new one.
                            autoRefreshLayout=False,
                            minZoom=0.1,
                            maxZoom=20,
                        ),
                        snapshot_menu,
                        html.Button(
                            [
                                html.I(className="bi bi-chevron-left mb-1"),
                                html.Img(
                                    src="/assets/nexia-icon.png?v=2",
                                    alt="NEXIA",
                                    className="nexia-edge-icon",
                                ),
                                html.Span("NEXIA", className="nexia-edge-label"),
                            ],
                            id="chat-edge-restore-btn",
                            type="button",
                            className="chat-edge-restore-btn",
                            title="Open NEXIA AI Assistant / 開啟 NEXIA AI 助手",
                        ),
                    ],
                ),
                dcc.Store(id="is-new-graph", data=False),
                dcc.Store(id="pmid-title-dict", data={}),
                dcc.Store(id="pmid-citation-dict", data={}),
                dcc.Store(id="memory-node-degree", data=1),
                dcc.Store(id="memory-graph-cut-weight", data=[0, 20]),
                dcc.Store(id="memory-cy-params", data=[]),
                dcc.Store(id="memory-graph-layout"),
                dcc.Store(id="memory-fcose-node-repulsion"),
                dcc.Store(id="memory-confidence-threshold", data=0.0),
                dcc.Store(id="session-language", data="English"),
                dcc.Store(id="twohop-highlight-paths", data=[]),
                dcc.Store(id="subnetwork-layout-trigger"),
                dcc.Store(id="sidebar-collapsed-store", storage_type="local", data=False),
            ],
            id="cy-graph-container",
            className="d-flex flex-column flex-grow-1 position-relative",
            style=cy_container_visibility.hidden,
        ),
    ],
    id="graph-panel",
    className="d-flex flex-column flex-grow-1 main-div",
)
