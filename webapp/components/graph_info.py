from __future__ import annotations

from urllib.parse import quote

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.utils import icon_download
from webapp.utils import display

_COMPACT_BOX_STYLE = {
    "width": "auto",
    "gridTemplateColumns": "20px auto",
    "gap": "4px",
    "justifyItems": "start",
}


def _svg_data_uri(inner: str) -> str:
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">{inner}</svg>'
    return "data:image/svg+xml;utf8," + quote(svg)


def create_legend_box(icon, text):
    return html.Div(
        [
            html.Img(src=dash.get_asset_url(icon), width=18, height=18),
            html.P(text, style={"fontSize": "11px"}),
        ],
        className="legend-box",
        style=_COMPACT_BOX_STYLE,
    )


def create_inline_legend_box(svg_inner: str, text: str):
    return html.Div(
        [
            html.Img(src=_svg_data_uri(svg_inner), width=18, height=18),
            html.P(text, style={"fontSize": "11px"}),
        ],
        className="legend-box",
        style=_COMPACT_BOX_STYLE,
    )


def _edge_key_item(svg_markup: str, label: str, title: str):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 12">{svg_markup}</svg>'
    return html.Span(
        [
            html.Img(src="data:image/svg+xml;utf8," + quote(svg), width=22, height=10, className="me-1"),
            html.Span(label, style={"fontSize": "10.5px"}),
        ],
        className="d-inline-flex align-items-center",
        title=title,
    )


edge_bridge_controls = html.Div(
    [
        html.Div(
            [
                dbc.Button(
                    "Find Bridges (A—B—C)",
                    id="find-edge-bridges-btn",
                    size="sm",
                    color="primary",
                    title="Uncover intermediate bridge nodes (A — B — C) between this directly connected pair from the full graph",
                ),
                dbc.Select(
                    id="edge-bridge-top-k",
                    options=[{"label": f"Top {n}", "value": n} for n in (3, 5, 10)],
                    value=5,
                    size="sm",
                    style={"width": "85px"},
                ),
                dbc.Select(
                    id="edge-bridge-max-hops",
                    options=[
                        {"label": "2-hop", "value": 2},
                        {"label": "3-hop", "value": 3},
                    ],
                    value=2,
                    size="sm",
                    style={"width": "80px"},
                ),
                dbc.Button(
                    "Undo",
                    id="edge-bridge-undo-btn",
                    size="sm",
                    color="secondary",
                    outline=True,
                    title="Remove the bridge nodes added by the last expansion",
                    style={"display": "none"},  # replaced by the canvas "Undo last addition"
                ),
            ],
            className="d-flex gap-2 align-items-center flex-wrap",
        ),
        html.Div(
            id="edge-bridge-status",
            className="small text-muted mt-1",
            style={"whiteSpace": "pre-line"},
        ),
    ],
    id="edge-bridge-controls",
    className="mb-2 pb-2 border-bottom",
)


edge_info = html.Div(
    [
        html.Div([
            html.H5("Edge Info", className="mb-0"),
            dbc.Button([icon_download(), "CSV"], id="export-edge-btn", size="sm",
                       title="Download edge data as CSV"),
        ], className="d-flex align-items-center justify-content-between flex-wrap gap-1 mb-2"),
        dcc.Download(id="export-edge-csv"),
        edge_bridge_controls,
        html.Div(id="edge-info"),
    ],
    id="edge-info-container",
    className="flex-grow-1",
    style=display.none,
)


EXPANDABLE_NODE_TYPES = [
    "Gene",
    "Chemical",
    "Disease",
    "Pathway",
    "BiologicalProcess",
    "Phenotype",
    "CellLine",
    "CellularComponent",
    "Species",
    "ProteinMutation",
    "DNAMutation",
    "SNP",
]

# Grow the view from the selected node using the full (unpruned) session
# graph, so a pathway can be followed hop by hop instead of being limited to
# the edges that survived the interactive-rendering caps.
node_expand_controls = html.Div(
    [
        html.Div(
            [
                dbc.Button(
                    "Expand neighbors",
                    id="expand-node-btn",
                    size="sm",
                    color="primary",
                    title="Add this node's strongest neighbors from the full graph "
                    "(click again for the next batch)",
                ),
                dbc.Select(
                    id="expand-node-count",
                    options=[{"label": str(n), "value": n} for n in (10, 25, 50)],
                    value=10,
                    size="sm",
                    style={"width": "70px"},
                ),
                dbc.Button(
                    "Undo",
                    id="expand-node-undo-btn",
                    size="sm",
                    color="secondary",
                    outline=True,
                    title="Remove the nodes added by the last expansion",
                    style={"display": "none"},  # replaced by the canvas "Undo last addition"
                ),
            ],
            className="d-flex gap-2 align-items-center",
        ),
        dcc.Dropdown(
            id="expand-node-types",
            options=EXPANDABLE_NODE_TYPES,
            multi=True,
            placeholder="All node types",
            className="mt-2",
        ),
        dbc.Checkbox(
            id="expand-node-multi-pmid",
            label="Only edges supported by ≥2 papers",
            value=True,
            className="mt-1",
        ),
        html.Div(id="expand-node-status", className="small text-muted mt-1"),
        dcc.Store(id="expand-node-history", data=[]),
    ],
    id="node-expand-controls",
    className="mb-2 pb-2 border-bottom",
)


node_info = html.Div(
    [
        html.H5("Node Info", className="text-center"),
        # Controls above the info body: a hub's PMID list can run to thousands
        # of rows, which would push them out of reach.
        node_expand_controls,
        html.Div(id="node-info"),
    ],
    id="node-info-container",
    className="flex-grow-1",
    style=display.none,
)


legend = html.Div(
    [
        html.Div(
            [
                create_legend_box("icon_species.svg", "Species"),
                create_legend_box("icon_chemical.svg", "Chemical"),
                create_legend_box("icon_gene.svg", "Gene"),
                create_legend_box("icon_disease.svg", "Disease"),
                create_legend_box("icon_cellline.svg", "CellLine"),
                create_legend_box("icon_dnamutation.svg", "DNAMutation"),
                create_legend_box("icon_proteinmutation.svg", "ProteinMutation"),
                create_legend_box("icon_snp.svg", "SNP"),
                create_inline_legend_box(
                    '<rect x="17.5" y="17.5" width="85" height="85" rx="23.84" fill="#E6AB02"/>',
                    "Biol. Process",
                ),
                create_inline_legend_box(
                    '<rect x="17.5" y="17.5" width="85" height="85" rx="23.84" fill="#B15928"/>',
                    "Phenotype",
                ),
                create_inline_legend_box(
                    '<polygon points="60,12 106,45 88,100 32,100 14,45" fill="#1B9E77"/>',
                    "Pathway",
                ),
                create_inline_legend_box(
                    '<polygon points="60,12 102,36 102,84 60,108 18,84 18,36" fill="#80B1D3"/>',
                    "Cell Comp.",
                ),
            ],
            style={
                "display": "grid",
                "gridTemplateColumns": "repeat(2, auto)",
                "columnGap": "8px",
                "rowGap": "2px",
            },
        ),
        html.Div(
            [
                _edge_key_item(
                    '<line x1="2" y1="6" x2="20" y2="6" stroke="#28a745" stroke-width="2.2"/>'
                    '<polygon points="20,2 27,6 20,10" fill="#28a745"/>',
                    "Act",
                    "Activation / upregulation (green arrow)",
                ),
                _edge_key_item(
                    '<line x1="2" y1="6" x2="23" y2="6" stroke="#dc3545" stroke-width="2.2"/>'
                    '<line x1="23" y1="2" x2="23" y2="10" stroke="#dc3545" stroke-width="2.5"/>',
                    "Inh",
                    "Inhibition / suppression (red T-bar)",
                ),
                _edge_key_item(
                    '<line x1="2" y1="6" x2="26" y2="6" stroke="#6c757d" stroke-width="2" stroke-dasharray="4,2"/>',
                    "Co",
                    "Literature co-mention (dashed gray)",
                ),
            ],
            className="d-flex align-items-center justify-content-between gap-2 mt-1 pt-1 border-top",
        ),
        # Shown while the canvas has a marked last addition (clientside_scripts_v10.js).
        html.Div(
            [html.Span(className="legend-new-swatch"), html.P("Newly added")],
            className="legend-box legend-new",
            id="legend-new-added",
            title="Nodes and links from the last unpinned Expand / Connect / bridge / chat-path addition "
            "(dashed). Undo removes them.",
        ),
        # Shown only when the displayed graph contains Supplement expansion states.
        html.Div(
            [
                html.Small("Supplement", className="legend-exp-title"),
                html.Div(
                    [
                        _edge_key_item(
                            '<line x1="2" y1="6" x2="26" y2="6" stroke="#059669" stroke-width="2.6"/>',
                            "New",
                            "New edge added by the supplement search (#059669)",
                        ),
                        _edge_key_item(
                            '<line x1="2" y1="6" x2="26" y2="6" stroke="#d97706" stroke-width="2.6"/>',
                            "Ext",
                            "Existing edge with new supporting papers (#d97706)",
                        ),
                        _edge_key_item(
                            '<line x1="2" y1="6" x2="26" y2="6" stroke="#dc2626" stroke-width="2.6" stroke-dasharray="4,2"/>',
                            "Conf",
                            "Possible opposing evidence (#dc2626 dashed)",
                        ),
                        html.Span(
                            [html.Span(className="legend-shared-swatch"), html.Span("Shared")],
                            className="d-inline-flex align-items-center gap-1",
                            title="Shared node present in both parent and supplement graphs (#2563eb border)",
                            style={"fontSize": "10px", "color": "#475569", "whiteSpace": "nowrap"},
                        ),
                    ],
                    className="d-flex align-items-center justify-content-between gap-2 flex-wrap",
                ),
            ],
            id="legend-expansion",
            className="legend-expansion mt-1 pt-1 border-top",
            title="Line color reflects supplement status; edge label text keeps the relation type color.",
        ),
        # One Undo for every way of adding to the network (Expand, Connect,
        # bridge paths, chat paths); shown while there is something to undo.
        html.Button(
            [html.I(className="bi bi-arrow-counterclockwise me-1"), "Undo last addition"],
            id="canvas-undo-btn",
            className="btn btn-sm btn-outline-success legend-undo",
            title="Remove the nodes and links added last",
        ),
    ],
    id="legend-container",
)

graph_info = html.Div([edge_info, node_info, legend], id="bottom-container", className="d-flex")
