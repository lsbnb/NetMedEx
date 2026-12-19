from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.utils import generate_param_title
from webapp.utils import display

def _layout_option(value: str, label: str) -> dict:
    """Build a Graph Layout dropdown option prefixed with a CSS schematic icon."""
    return {
        "label": html.Span(
            [
                html.Span(
                    className=f"gl-ico gl-ico-{value}",
                    **{"aria-hidden": "true"},
                ),
                html.Span(label, className="gl-lbl"),
            ],
            className="gl-item",
        ),
        "value": value,
        "search": label,
    }


# Layout used by the Arrange toggle (Find & Focus) and by graph rebuilds.
graph_layout = dcc.Dropdown(
    id="graph-layout",
    options=[
        _layout_option("preset", "Preset"),
        _layout_option("fcose", "fCose"),
        _layout_option("pathway_lr", "Pathway Flow (A → … → B)"),
        _layout_option("hierarchical", "Hierarchical Flow (Top-Down)"),
        _layout_option("cose", "Cose"),
        _layout_option("circle", "Circle"),
        _layout_option("grid", "Grid"),
        _layout_option("random", "Random"),
        _layout_option("concentric", "Concentric"),
        _layout_option("breadthfirst", "Breadthfirst"),
    ],
    value="fcose",
    optionHeight=36,
    clearable=False,
    style={"color": "#1f0737", "minWidth": "0"},
    className="text-dark flex-grow-1",
)

# fCoSE node repulsion (Display > Advanced; shown when fCoSE is chosen).
fcose_repulsion = html.Div(
    [
        generate_param_title(
            "Node Repulsion",
            "Higher values push nodes further apart, reducing crowding in dense networks.",
        ),
        dcc.Slider(
            id="fcose-node-repulsion",
            min=20000,
            max=300000,
            step=10000,
            value=90000,
            marks={20000: "20k", 90000: "90k", 180000: "180k", 300000: "300k"},
            tooltip={"placement": "bottom", "always_visible": True},
        ),
    ],
    id="fcose-repulsion-wrapper",
    className="mt-2",
    style=display.hidden_panel,
)


minimal_degree = html.Div(
    [
        generate_param_title(
            "Minimal Degree",
            "Keep nodes with at least this many links on screen, to show the core of the network.\n"
            "Links are counted in the current view (in Question focus, the focus subnetwork), "
            "repeatedly, so no remaining node has fewer. Question entities and nodes you added "
            "always stay.\n"
            "Filtered nodes are removed from the view (Search Nodes cannot find them); "
            "set the degree back to 1 to show them again.",
        ),
        html.Div(
            [
                html.Button(
                    "All (Degree ≥ 1)",
                    id="btn-degree-all",
                    className="btn btn-sm btn-outline-secondary py-0 px-2 me-1 mb-1",
                    title="Show all nodes in the network (including degree 1 nodes)",
                ),
                html.Button(
                    "Backbone (Degree ≥ 2)",
                    id="btn-degree-backbone",
                    className="btn btn-sm btn-outline-primary py-0 px-2 me-1 mb-1",
                    title="Filter degree 1 nodes to reveal the primary backbone structure",
                ),
                html.Button(
                    "Hubs (Degree ≥ 3)",
                    id="btn-degree-hubs",
                    className="btn btn-sm btn-outline-success py-0 px-2 mb-1",
                    title="Keep only core hub nodes with degree 3 or higher",
                ),
            ],
            className="d-flex flex-wrap gap-1 mb-2",
        ),
        dcc.Slider(
            id="node-degree",
            min=1,
            max=20,
            step=1,
            value=1,
            marks={1: "1", 2: "2", 3: "3", 5: "5", 10: "10", 15: "15", 20: "20"},
            tooltip={"placement": "bottom", "always_visible": True},
            # Presets only: in a question-focus view anything above ~5 leaves
            # only the question entities, so the 1-20 slider is not shown.
            className="d-none",
        ),
    ],
    className="param",
)

edge_weight_cutoff = html.Div(
    [
        generate_param_title(
            "Edge Weight Cutoff",
            (
                "Filter edges by normalized weight (0-20):\n"
                "• Frequency mode: Co-occurrence count (scaled to 0-20 relative to max)\n"
                "• NPMI mode: Raw NPMI score (0.3-1.0) scaled to 6-20 range:\n"
                "   - 6 - 10 (NPMI 0.3-0.5, Broad Association): Common comorbidities\n"
                "   - 10 - 16 (NPMI 0.5-0.8, Specific Association): Precise mechanisms\n"
                "   - 16 - 20 (NPMI 0.8-1.0, Strong Coupling): Medical definitions"
            ),
            id="edge-weight-cutoff-label",
        ),
        dcc.RangeSlider(
            id="graph-cut-weight",
            min=0,
            max=20,
            step=1,
            value=[0, 20],
            marks={i: str(i) for i in range(0, 21, 5)},
            tooltip={"placement": "bottom", "always_visible": False},
        ),
    ],
    id="edge-weight-cutoff-wrapper",
    className="param",
    # Replaced by the single Edge strength slider; kept at the full range so it
    # never filters unseen (its NPMI default of 0.3 used to remove edges).
    style={"display": "none"},
)


# Grow the view by linking any entity in the full graph to the graph's core
# (anchor) nodes through its best few-hop paths -- see callbacks/node_connect.py.
core_connect = html.Div(
    [
        generate_param_title(
            "Connect to Core Nodes",
            "【Overview】\n"
            "Search for entities from the full knowledge base that are not currently displayed in the network "
            "(e.g. specific genes, miRNAs, diseases, or drugs), and automatically find and add their most informative, "
            "high-confidence paths to the core nodes.\n\n"
            "【Usage】\n"
            "1. Search and select the external entities you want to expand.\n"
            "2. Set Max hops (maximum intermediate hops, default 3).\n"
            "3. Click 'Add & connect' to add the new entities and their connecting paths to the network.\n\n"
            "【Note】\n"
            "• If a selected entity already exists in the current network view, the system will highlight and focus on it directly without duplicating nodes.\n"
            "• The algorithm favors paths with fewer hops and higher literature support, while excluding generic terms and Species nodes as intermediates.",
        ),
        dcc.Dropdown(
            id="connect-node-select",
            options=[],
            placeholder="Search entities to expand, e.g. miR-21, NLRP3",
            multi=True,
            searchable=True,
            clearable=True,
        ),
        html.Div(
            [
                html.Span("Max hops", className="small me-2"),
                dcc.Dropdown(
                    id="connect-max-hops",
                    options=[{"label": str(n), "value": n} for n in (1, 2, 3, 4)],
                    value=3,
                    clearable=False,
                    style={"width": "70px"},
                ),
                html.Button(
                    "Add & connect",
                    id="connect-node-btn",
                    className="btn btn-primary btn-sm ms-auto",
                ),
                html.Button(
                    "Undo",
                    id="connect-undo-btn",
                    className="btn btn-outline-secondary btn-sm ms-2",
                    title="Remove the nodes added by the last Connect or Expand",
                    style={"display": "none"},  # replaced by the canvas "Undo last addition"
                ),
            ],
            className="d-flex align-items-center mt-2",
        ),
        html.Div(
            [
                dbc.Switch(
                    id="search-bridge-mode-toggle",
                    label="Include indirect bridges (A → B → C) for linked pairs",
                    value=True,
                    className="small mb-0 mt-2",
                ),
                dbc.Tooltip(
                    "Applies to Connect to Core Nodes and comma-separated queries: "
                    "even when two entities already have a direct 1-hop edge, also include 2-hop bridging paths.",
                    target="search-bridge-mode-toggle",
                    placement="right",
                ),
            ],
        ),
        html.Div(
            id="connect-node-status",
            className="small text-muted mt-1",
            style={"whiteSpace": "pre-line"},
        ),
    ],
    className="param",
)
