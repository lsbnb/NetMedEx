from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.utils import generate_param_title
from webapp.utils import display

graph_layout = html.Div(
    [
        generate_param_title(
            "Graph Layout",
            "Select layout algorithm. When nodes are highlighted (via Search, Path focus, or selection), reorganizes only the highlighted subnetwork. Otherwise, rearranges the full network.",
        ),
        dcc.Dropdown(
            id="graph-layout",
            options=[
                {"label": "Preset", "value": "preset"},
                {"label": "fCose", "value": "fcose"},
                {"label": "Hierarchical Flow (A → B → C)", "value": "hierarchical"},
                {"label": "Cose", "value": "cose"},
                {"label": "Circle", "value": "circle"},
                {"label": "Grid", "value": "grid"},
                {"label": "Random", "value": "random"},
                {"label": "Concentric", "value": "concentric"},
                {"label": "Breadthfirst", "value": "breadthfirst"},
            ],
            value="fcose",
            style={"width": "100%", "color": "#1f0737"},
            className="text-dark",
        ),
        # Node Repulsion slider (visible only when fcose is selected)
        html.Div(
            [
                generate_param_title(
                    "Node Repulsion",
                    "Higher values push nodes further apart, reducing crowding in dense networks.",
                ),
                dcc.Slider(
                    id="fcose-node-repulsion",
                    min=10000,
                    max=200000,
                    step=5000,
                    value=45000,
                    marks={10000: "10k", 45000: "45k", 100000: "100k", 200000: "200k"},
                    tooltip={"placement": "bottom", "always_visible": True},
                ),
            ],
            id="fcose-repulsion-wrapper",
            className="mt-2",
            style=display.hidden_panel,
        ),
    ],
    className="param",
)


minimal_degree = html.Div(
    [
        generate_param_title(
            "Minimal Degree",
            "Filter peripheral low-degree nodes to highlight the core network backbone and reduce clutter.\n"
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
            "• The algorithm favors paths with fewer hops and higher literature support, while automatically penalizing generic hub detours.",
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
                ),
            ],
            className="d-flex align-items-center mt-2",
        ),
        html.Div(
            id="connect-node-status",
            className="small text-muted mt-1",
            style={"whiteSpace": "pre-line"},
        ),
    ],
    className="param",
)
