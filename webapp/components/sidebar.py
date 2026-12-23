from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.advanced_settings import advanced_settings
from webapp.components.discovery import discovery
from webapp.components.graph_tools import (
    core_connect,
    edge_weight_cutoff,
    fcose_repulsion,
    graph_layout,
    minimal_degree,
)
from webapp.components.utils import (
    collapsible_section,
    generate_param_title,
    icon_download,
    nexia_surf,
    stat_chip,
)
from webapp.utils import display

api_or_file = html.Div(
    [
        html.Div(
            [
                generate_param_title(
                    "Source",
                    (
                        "PubTator3 API: Search + Network Generation\n"
                        "PubTator File: Network Generation from PubTator File\n"
                        "Graph File: Load a previously exported NetMedEx graph (.pkl) to skip re-analysis"
                    ),
                ),
                dbc.RadioItems(
                    id="api-toggle-items",
                    options=[
                        {"label": "PubTator3 API", "value": "api"},
                        {"label": "PubTator File", "value": "file"},
                        {"label": "Graph File (.pkl)", "value": "graph_file"},
                    ],
                    value="api",
                    inline=True,
                    style={"fontSize": "0.76rem"},
                ),
            ],
            className="param",
        )
    ],
    id="api-toggle",
)

pubtator_file = html.Div(
    [
        html.Div(
            [
                generate_param_title(
                    "PubTator File",
                    "The file downloaded using the 'PubTator File' button after running the 'PubTator3 API'",
                ),
                dcc.Upload(
                    id="pubtator-file-data",
                    children=html.Div(
                        ["Drag and Drop or ", html.A("Select Files", className="hyperlink")],
                        className="upload-box form-control",
                    ),
                ),
                html.Div(id="pubtator-file-upload"),
            ],
            className="param",
        )
    ],
    style=display.none,
    id="pubtator-file-wrapper",
)

# Define permanent upload components to ensure IDs always exist in layout
# Note: pmid-file-data is now managed in input_type_update.py

graph_file = html.Div(
    [
        html.Div(
            [
                generate_param_title(
                    "Graph File (.pkl)",
                    "Load a NetMedEx graph file (.pkl) exported from the Graph Panel. "
                    "Restores the full graph including semantic analysis results — no re-processing needed.",
                ),
                dcc.Upload(
                    id="graph-file-data",
                    accept=".pkl",
                    children=html.Div(
                        [
                            html.Div(
                                [
                                    "Drag and Drop or ",
                                    html.A("Select .pkl File", className="hyperlink"),
                                ],
                                className="upload-box form-control",
                                id="graph-file-upload-trigger",
                            ),
                        ],
                        style={"cursor": "pointer"},
                    ),
                    style={"width": "100%"},
                ),
                html.Div(id="graph-file-upload"),
            ],
            className="param",
        )
    ],
    style=display.none,
    id="graph-file-wrapper",
)

api_params = html.Div(
    [
        # --- Always visible: Search Type ---
        html.Div(
            [
                generate_param_title(
                    "Search Type",
                    (
                        "Text Search: Use keywords to retrieve relevant articles (use double quotes to match whole words and AND/OR to combine keywords)\n"
                        "Gene List (OR Query): Paste a list of genes to retrieve articles mentioning ANY of them (automatically formatted)\n"
                        "PMID: Retrieve articles by PubMed Identifier (PMID)\n"
                        "PMID File: Retrieve articles by a text file of PMIDs (one per line)"
                    ),
                ),
                dcc.Dropdown(
                    id="input-type-selection",
                    options=[
                        {"label": "Text Search", "value": "query"},
                        {"label": "Gene List (OR Query)", "value": "gene_list"},
                        {"label": "PMID", "value": "pmids"},
                        {"label": "PMID File", "value": "pmid_file"},
                    ],
                    value="query",
                    style={"width": "100%"},
                ),
            ],
            className="param",
        ),
        # --- Always visible: AI Search ---
        html.Div(
            [
                html.Div(
                    [
                        dbc.Switch(
                            id="ai-search-toggle",
                            value=False,
                            className="me-2",
                        ),
                        html.Span(
                            [
                                html.I(
                                    className="bi bi-stars me-1",
                                    style={"color": "var(--nm-teal, #0f5e59)"},
                                ),
                                "AI Search",
                            ],
                            className="fw-bold me-2",
                            style={"fontSize": "0.9rem"},
                        ),
                        html.Small(
                            "— LLM translates your query into PubTator format",
                            className="text-muted",
                            style={"fontSize": "0.78rem"},
                        ),
                    ],
                    className="d-flex align-items-center flex-wrap",
                ),
                html.Div(
                    [
                        dbc.Switch(
                            id="mechanism-focus-toggle",
                            value=False,
                            className="me-2",
                        ),
                        html.Span(
                            [
                                html.I(
                                    className="bi bi-diagram-3 me-1",
                                    style={"color": "var(--nm-teal, #0f5e59)"},
                                ),
                                "Mechanism focus",
                            ],
                            className="fw-bold me-2",
                            style={"fontSize": "0.9rem"},
                        ),
                        html.Small(
                            "— prefer papers on pathways and molecular mechanisms. Helps when the "
                            "top results are mostly clinical studies (e.g. diet, exercise); can make "
                            "already-mechanistic topics less on-topic.",
                            className="text-muted",
                            style={"fontSize": "0.78rem"},
                        ),
                    ],
                    className="d-flex align-items-center flex-wrap mt-1",
                    title="Adds: AND (\"signaling pathway\" OR \"molecular mechanism\" OR \"mechanism of action\" "
                          "OR \"network pharmacology\" OR \"regulatory network\"). If fewer than 20 papers match, "
                          "the search runs without it.",
                ),
            ],
            className="param",
        ),
        # --- Always visible: Query ---
        html.Div(
            [
                generate_param_title(
                    "Query",
                    "Enter PMIDs (comma-separated), keywords, or natural language if AI Search is enabled.",
                ),
                dbc.Textarea(
                    placeholder="ex: COVID-19 AND PON1\nor paste a list of PMIDs (separate with comma or newline)...",
                    id="data-input",
                    style={"width": "100%", "minHeight": "120px", "resize": "vertical"},
                    className="form-control",
                ),
            ],
            id="input-type",
            className="param",
        ),
    ],
    id="api-wrapper",
)

search_options = [
        html.Div(
            [
                generate_param_title("Sort", "Sort articles by recency or relevance"),
                dbc.RadioItems(
                    id="sort-toggle-methods",
                    options=[
                        {"label": "Recency", "value": "date"},
                        {"label": "Relevance", "value": "score"},
                    ],
                    value="score",
                    inline=True,
                ),
            ],
            className="param",
        ),
        html.Div(
            [
                html.Div(
                    [
                        generate_param_title(
                            "PubTator Parameters",
                            (
                                "Use MeSH Vocabulary: Replace original text in articles with standardized MeSH terms\n"
                                "Full Text: Build network from full-text articles if available, defaulting to abstracts otherwise (not recommended to enable)\n"
                                "Fetch Citation Counts: Fetch citation counts via NIH iCite batch API (fast, with OpenCitations fallback)"
                            ),
                        ),
                    ],
                    className="flex-grow-1",
                ),
                dbc.Checklist(
                    options=[
                        {"label": "Use MeSH Vocabulary", "value": "use_mesh"},
                        {"label": "Full Text", "value": "full_text"},
                        {"label": "Fetch Citation Counts", "value": "fetch_citations"},
                    ],
                    id="pubtator-params",
                    value=["use_mesh", "fetch_citations"],
                    switch=True,
                    inline=True,
                    style={"fontSize": "0.76rem"},
                ),
            ],
            className="param",
        ),
]


network_params = html.Div(
    [
        html.Div(
            [
                generate_param_title(
                    "Node Filter",
                    (
                        "All: Retain all annotations\n"
                        "MeSH: Retain annotations with standardized MeSH terms only\n"
                        "BioREx Relation: Retain annotations with high-confidence relationships from PubTator3 BioREx model"
                    ),
                ),
                dcc.Dropdown(
                    id="node-type",
                    options=[
                        {"label": "All", "value": "all"},
                        {"label": "MeSH", "value": "mesh"},
                        {"label": "BioREx Relation", "value": "relation"},
                    ],
                    value="all",
                    style={"width": "100%"},
                ),
            ],
            className="param",
        ),
        html.Div(
            [
                generate_param_title(
                    "Edge Construction Method",
                    (
                        "Semantic Analysis (default): LLM-based relationship extraction (balanced "
                        "precision/recall) ⚡ — required for Chat's Layer 3 (Causal Biomedical Mechanism) "
                        "to produce graph-grounded causal reasoning. Time depends on model and hardware. Progress "
                        "is reported live during network construction. Requires an LLM API key.\n"
                        "Co-occurrence: Fast, free edge creation based on entity co-mentions (high recall), "
                        "with no API key needed — use this if you haven't configured an LLM yet. Produces "
                        "only symmetric/undirected edges, so Layer 3 will mostly skip or fall back to a "
                        "low-confidence text-only summary.\n"
                        "BioREx Relations Only: Use only expert-curated relationships (high precision, low coverage)"
                    ),
                ),
                dcc.Dropdown(
                    id="edge-method",
                    options=[
                        {"label": "Semantic Analysis (LLM) ⚡", "value": "semantic"},
                        {"label": "Co-occurrence (Fast)", "value": "co-occurrence"},
                        {"label": "BioREx Relations Only", "value": "relation"},
                    ],
                    value="semantic",
                    style={"width": "100%"},
                ),
            ],
            className="param",
        ),
        html.Div(
            [
                html.Div(
                    [
                        html.Small(
                            "⚠️ Semantic analysis requires LLM configuration and may incur API costs.",
                            className="text-warning",
                        ),
                    ],
                    className="mb-2",
                ),
                generate_param_title(
                    "Semantic Confidence Threshold",
                    (
                        "Suggested Settings:\n"
                        "• 0.3 - 0.5: Recommended (Balanced recall & precision)\n"
                        "• > 0.7: Strict (High-confidence evidence)\n"
                        "• < 0.2: Exploratory (Weak/novel associations)"
                    ),
                ),
                dcc.Slider(
                    0,
                    1.0,
                    0.05,
                    value=0.4,
                    marks={0: "0.0", 0.4: "0.4", 0.7: "0.7", 1.0: "1.0"},
                    id="semantic-threshold",
                    tooltip={"placement": "bottom", "always_visible": True},
                ),
            ],
            className="param",
            id="semantic-options",
            style=display.hidden_panel,
        ),
        html.Div(
            [
                generate_param_title(
                    "Weighting Method",
                    (
                        "Frequency: Calculate edge weights using co-occurence counts\n"
                        "NPMI: Calulate edge weights using normalized mutual pointwise information"
                    ),
                ),
                dcc.Dropdown(
                    id="weighting-method",
                    options=[
                        {"label": "Frequency", "value": "freq"},
                        {"label": "NPMI", "value": "npmi"},
                    ],
                    value="npmi",
                    style={"width": "100%"},
                ),
            ],
            className="param",
        ),
    ],
    id="cy-wrapper",
)

# Semantic coloring constants
COLOR_POSITIVE = "#28a745"  # Green
COLOR_NEGATIVE = "#dc3545"  # Red
COLOR_NEUTRAL = "#999999"  # Gray

NODE_TYPE_OPTIONS = [
    {"label": "Gene", "value": "Gene"},
    {"label": "Disease", "value": "Disease"},
    {"label": "Chemical", "value": "Chemical"},
    {"label": "Phenotype", "value": "Phenotype"},
    {"label": "Pathway", "value": "Pathway"},
    {"label": "BiologicalProcess", "value": "BiologicalProcess"},
    {"label": "CellularComponent", "value": "CellularComponent"},
    {"label": "Species", "value": "Species"},
    {"label": "CellLine", "value": "CellLine"},
    {"label": "DNAMutation", "value": "DNAMutation"},
    {"label": "ProteinMutation", "value": "ProteinMutation"},
    {"label": "SNP", "value": "SNP"},
    {"label": "Community", "value": "Community"},
]

EDGE_TYPE_OPTIONS = [
    {"label": "activates", "value": "activates"},
    {"label": "promotes", "value": "promotes"},
    {"label": "inhibits", "value": "inhibits"},
    {"label": "suppresses", "value": "suppresses"},
    {"label": "regulates", "value": "regulates"},
    {"label": "treats", "value": "treats"},
    {"label": "causes", "value": "causes"},
    {"label": "associated with", "value": "associated_with"},
    {"label": "interacts with", "value": "interacts_with"},
    {"label": "co-mention", "value": "co_mention"},
]


progress = html.Div(
    [
        dbc.Card(
            [
                dbc.CardBody(
                    [
                        # Progress header
                        html.H5(
                            "Progress",
                            className="d-flex align-items-center mb-2",
                        ),
                        nexia_surf(),
                        # Progress bar with percentage display
                        dbc.Progress(
                            id="progress",
                            value=0,
                            max=100,
                            animated=True,
                            striped=True,
                            label="0%",
                            style={"height": "25px"},
                            className="mb-3",
                        ),
                        # Status message with icon
                        html.Div(
                            [
                                html.I(
                                    className="bi bi-arrow-repeat spin me-2 text-primary flex-shrink-0",
                                    style={"fontSize": "1.1rem"},
                                ),
                                html.Span("", id="progress-status", className="text-dark small fw-semibold"),
                            ],
                            className="d-flex align-items-center mt-2",
                        ),
                    ]
                )
            ],
            className="shadow-sm mb-3",
            id="progress-card",
            style=display.none,
        ),
        # Submit and Reset buttons
        html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-search me-2"), "Submit"],
                    id="submit-button",
                    color="primary",
                    size="lg",
                    className="mb-2 d-inline-flex align-items-center justify-content-center",
                    style={"borderRadius": "8px", "flex": "2"},
                ),
                dbc.Button(
                    [html.I(className="bi bi-arrow-counterclockwise me-2"), "Reset"],
                    id="reset-button",
                    color="danger",
                    size="lg",
                    className="mb-2 d-inline-flex align-items-center justify-content-center",
                    style={"borderRadius": "8px", "flex": "1"},
                ),
            ],
            className="d-flex gap-2 w-100",
        ),
        html.Div(id="output"),
    ],
    id="progress-wrapper",
)

export_buttons = html.Div(
    [
        generate_param_title(
            "Download as",
            (
                "Image: use the camera button on the graph (PNG / JPG, whole network or view).\n"
                "HTML/XGMML: Browser previews or Cytoscape import (preserves full network depth).\n"
                "PubTator: Original annotation file for re-analysis.\n"
                "RIS (EndNote): Full bibliographic metadata (authors, journal, DOI) for citation management.\n"
                "Graph (.pkl): Complete analysis state (including semantic results) for instant restoration."
            ),
        ),
        html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-camera-fill me-1"), "Image (PNG)"],
                    id="export-btn-png",
                    className="export-btn d-none",  # the camera menu on the canvas saves images
                    title="Save the network as drawn (layout, filters, highlights) as a high-resolution PNG",
                ),
                dbc.Button(
                    [icon_download(), "HTML"], id="export-btn-html", className="export-btn"
                ),
                dcc.Download(id="export-html"),
                dbc.Button(
                    [icon_download(), "XGMML"], id="export-btn-xgmml", className="export-btn"
                ),
                dcc.Download(id="export-xgmml"),
                dbc.Button(
                    [icon_download(), "PubTator"],
                    id="download-pubtator-btn",
                    className="export-btn",
                    color="success",
                ),
                dcc.Download(id="download-pubtator"),
                dbc.Button(
                    [icon_download(), "RIS (EndNote)"],
                    id="export-btn-ris",
                    className="export-btn",
                    color="info",
                ),
                dcc.Download(id="export-ris"),
                dbc.Button(
                    [icon_download(), "Graph (.pkl)"],
                    id="export-btn-graph",
                    className="export-btn",
                    color="warning",
                ),
                dcc.Download(id="export-graph"),
            ],
            className="d-flex gap-2 flex-wrap mt-1",
        ),
    ],
    className="param export-container",
)

# ---- Search tab: same collapsible-section layout as the Graph tab -----------
source_section = collapsible_section(
    "search-section-source",
    "bi-search",
    "Data Source & Query",
    "PubTator3 search, PubTator or .pkl file",
    [api_or_file, api_params, pubtator_file, graph_file],
    is_open=True,
)

# Only meaningful for a PubTator3 API search: input_type_update.py hides this
# section (together with api-wrapper) when a file source is selected.
search_options_section = collapsible_section(
    "search-section-options",
    "bi-sliders",
    "Search Options",
    "sort, MeSH, full text, citations",
    search_options,
)

network_section = collapsible_section(
    "search-section-network",
    "bi-diagram-3",
    "Network Construction",
    "edge method, threshold, weighting",
    [network_params],
)

# Earlier searches of this browser (webapp/callbacks/search_history.py).
join_history_modal = dbc.Modal(
    [
        dbc.ModalHeader(
            dbc.ModalTitle(
                [html.I(className="bi bi-union me-2"), "Join Selected Networks"],
                className="h6 mb-0",
            ),
            close_button=True,
        ),
        dbc.ModalBody(
            [
                html.Div(id="join-history-preview-summary", className="join-history-preview mb-3"),
                html.Div(
                    [
                        dbc.Label(
                            "Joined Network Name / Integrated Research Question",
                            html_for="join-history-query-input",
                            className="small fw-semibold mb-0",
                        ),
                        dbc.Button(
                            [html.I(className="bi bi-stars me-1"), "Suggest with LLM"],
                            id="join-history-suggest-btn",
                            size="sm",
                            color="link",
                            className="p-0 ms-auto text-decoration-none",
                        ),
                    ],
                    className="d-flex align-items-center mb-1",
                ),
                dcc.Loading(
                    dbc.Textarea(
                        id="join-history-query-input",
                        rows=3,
                        placeholder="Enter a name or integrated research question for the joined network...",
                    ),
                    type="dot",
                ),
                html.Div(id="join-history-llm-note", className="small text-muted mt-1 mb-3"),
                dbc.Label(
                    "Merge Mode",
                    className="small fw-semibold mb-1",
                ),
                dbc.RadioItems(
                    id="join-history-mode",
                    value="union",
                    options=[
                        {
                            "label": "Full Union (all deduplicated papers & entities; shared hubs prioritized in Question Focus)",
                            "value": "union",
                        },
                        {
                            "label": "Shared Core Focus (cross-search shared entities + connecting bridges)",
                            "value": "shared",
                        },
                    ],
                    className="small",
                ),
                html.Div(id="join-history-status", className="mt-2"),
            ]
        ),
        dbc.ModalFooter(
            [
                dbc.Button(
                    "Cancel",
                    id="join-history-cancel-btn",
                    color="secondary",
                    outline=True,
                    size="sm",
                ),
                dcc.Loading(
                    dbc.Button(
                        [html.I(className="bi bi-diagram-3 me-1"), "Create Joined Network"],
                        id="join-history-confirm-btn",
                        color="primary",
                        size="sm",
                    ),
                    type="dot",
                ),
            ]
        ),
    ],
    id="join-history-modal",
    is_open=False,
    centered=True,
    size="md",
)

history_section = collapsible_section(
    "search-section-history",
    "bi-clock-history",
    "Search History",
    [html.Span(id="search-history-count", className="me-1"), "view, join, re-run or delete"],
    [
        html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-union me-1"), html.Span("Join Selected", id="history-join-btn-label")],
                    id="history-open-join-modal-btn",
                    size="sm",
                    color="primary",
                    className="search-history-join-btn",
                    disabled=True,
                ),
                html.Div(
                    [
                        dbc.Button(
                            html.I(className="bi bi-eye"),
                            id="history-bulk-view-btn",
                            className="search-history-btn",
                            title="View selected network (select 1 item)",
                            disabled=True,
                        ),
                        dbc.Button(
                            html.I(className="bi bi-arrow-repeat"),
                            id="history-bulk-rerun-btn",
                            className="search-history-btn",
                            title="Re-run selected search (select 1 item)",
                            disabled=True,
                        ),
                        dbc.Button(
                            html.I(className="bi bi-trash"),
                            id="history-bulk-delete-btn",
                            className="search-history-btn search-history-delete",
                            title="Delete selected searches and their saved networks",
                            disabled=True,
                        ),
                    ],
                    className="search-history-actions ms-auto me-1",
                ),
                dbc.Button(
                    "Clear",
                    id="history-clear-selection-btn",
                    size="sm",
                    color="link",
                    className="search-history-clear-btn",
                ),
            ],
            id="search-history-join-bar",
            className="search-history-join-bar",
            style={"display": "none"},
        ),
        html.Div(id="search-history-panel"),
        dcc.ConfirmDialog(id="search-history-delete-confirm"),
        dcc.Store(id="search-history-delete-pending"),
        dcc.Store(id="search-history-rerun"),
        dcc.Store(id="search-history-selected-tokens", data=[]),
        join_history_modal,
    ],
)

search_panel = html.Div(
    [
        dcc.Store(id="supplement-request"),
        dcc.Store(id="supplement-pending"),
        html.Div([
            html.Strong(id="supplement-caption"),
            dbc.Button("Cancel",id="cancel-supplement",color="link",size="sm"),
        ],id="supplement-banner",hidden=True,className="alert alert-info small py-1"),
        source_section,
        history_section,
        search_options_section,
        network_section,
        html.Div(progress, className="search-run-block"),
    ],
    id="search-panel",
)

_graph_section = collapsible_section
_stat = stat_chip


network_stats_bar = html.Div(
    [
        _stat("bi-file-earmark-text", "stat-articles", "articles"),
        _stat("bi-circle-fill", "stat-nodes", "nodes"),
        _stat("bi-share", "stat-edges", "edges"),
        html.I(
            className="bi bi-info-circle graph-stat-info",
            id="network-stats-info",
        ),
        dbc.Tooltip(
            "Articles counts unique PMIDs linked to relationships (edges) in the current graph. "
            "It may be smaller than the Chat panel count because it excludes isolated nodes without edges.",
            target="network-stats-info",
            placement="bottom",
        ),
    ],
    className="graph-stats-bar",
)

provenance_section = _graph_section(
    "graph-section-provenance",
    "bi-journal-text",
    "Data Source",
    "how this graph was built",
    [
        html.Div(
            "Open a graph to see how it was built.",
            id="graph-provenance-body",
            className="graph-provenance-body",
        ),
        html.Div(
            [
                dcc.Clipboard(
                    target_id="graph-provenance-text",
                    title="Copy build settings as text (e.g. for a Methods section)",
                    className="graph-provenance-copy",
                ),
                html.Span("Copy as text", className="graph-provenance-copy-label"),
            ],
            className="graph-provenance-actions",
        ),
        html.Pre(id="graph-provenance-text", style={"display": "none"}),
    ],
)

graph_view_toggle = html.Div(
    [
        generate_param_title(
            "View",
            "Question focus: the entities named in your question (outlined, in the centre),\n"
            "the links between them and their 5 strongest neighbours, arranged in rings\n"
            "by distance from the question.\n"
            "Overly generic hub/host terms (e.g., patients, tumor, cancer when a specific\n"
            "cancer is named) are automatically deprioritized so specific mechanistic genes,\n"
            "compounds, and pathways take priority.\n"
            "The whole literature network stays available as the base map: add nodes with\n"
            "Expand Network or by tapping a node; filters apply to both.\n\n"
            "Full network: every entity that passes the filters.",
        ),
        dbc.RadioItems(
            id="graph-view-mode",
            options=[
                {"label": "Question focus", "value": "focus"},
                {"label": "Full network", "value": "full"},
            ],
            value="focus",
            inline=True,
            className="graph-view-toggle",
        ),
        html.Div(id="graph-view-status", className="graph-view-status"),
    ],
    className="param",
)

find_focus_section = _graph_section(
    "graph-section-find",
    "bi-search",
    "View & Explore",
    "view, paths, highlight, arrange",
    [
        graph_view_toggle,
        dbc.RadioItems(
            id="explore-mode-toggle",
            options=[
                {"label": "Path Finder (A → B)", "value": "paths"},
                {"label": "Highlight Nodes", "value": "search"},
            ],
            value="paths",
            inline=True,
            className="explore-mode-tabs mb-2",
        ),
        html.Div(
            [
                html.Div(
                    [
                        html.Div(
                            [
                                html.Span(
                                    "Search",
                                    className="small text-muted me-1",
                                ),
                                dbc.Button(
                                    [html.I(className="bi bi-arrows-expand me-1"), "Broad"],
                                    id="path-mode-explore-btn",
                                    color="primary",
                                    outline=True,
                                    size="sm",
                                    className="flex-grow-1 py-0",
                                    style={"fontSize": "0.78rem"},
                                ),
                                dbc.Tooltip(
                                    "Broad search: Follow arrows OFF, Exclude generic OFF, Max hops 3, Rank by Balanced.",
                                    target="path-mode-explore-btn",
                                    placement="top",
                                ),
                                dbc.Button(
                                    [html.I(className="bi bi-shield-check me-1"), "Strict"],
                                    id="path-mode-verify-btn",
                                    color="primary",
                                    outline=False,
                                    size="sm",
                                    className="flex-grow-1 py-0",
                                    style={"fontSize": "0.78rem"},
                                ),
                                dbc.Tooltip(
                                    "Strict search: Follow arrows ON, Exclude generic ON, Max hops 3, Rank by Question + evidence.",
                                    target="path-mode-verify-btn",
                                    placement="top",
                                ),
                            ],
                            className="d-flex align-items-center gap-1 mb-2",
                        ),
                        html.Div(
                            [
                                html.Div(
                                    dcc.Dropdown(
                                        id="path-source-select",
                                        options=[],
                                        placeholder="Start A (node, @gene:mi, miRNA)...",
                                        clearable=True,
                                        style={"width": "100%"},
                                    ),
                                    className="flex-grow-1",
                                    style={"minWidth": "0"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-down-up"),
                                    id="path-swap-btn",
                                    color="light",
                                    outline=True,
                                    size="sm",
                                    title="Swap Start (A) and End (B)",
                                    className="px-2",
                                    style={"flexShrink": 0},
                                ),
                            ],
                            className="d-flex gap-1 align-items-center mb-1",
                        ),
                        dcc.Dropdown(
                            id="path-target-select",
                            options=[],
                            placeholder="End B (node, @disease, @pathway)...",
                            clearable=True,
                            className="mb-1",
                        ),
                        html.Div(
                            [
                                html.Div(
                                    [
                                        html.Div(
                                            dcc.Dropdown(
                                                id="path-via-filter",
                                                options=[],
                                                value=None,
                                                placeholder="Via middle node (optional: node, @gene, miRNA)...",
                                                clearable=True,
                                            ),
                                            className="flex-grow-1",
                                            style={"minWidth": "0"},
                                        ),
                                        dbc.Button(
                                            html.I(className="bi bi-plus-lg"),
                                            id="path-via-add-btn",
                                            color="light",
                                            outline=True,
                                            size="sm",
                                            title="Add a second Via node or category",
                                            className="px-2",
                                            style={"flexShrink": 0},
                                        ),
                                    ],
                                    className="d-flex gap-1 align-items-center mb-1",
                                ),
                                html.Div(
                                    [
                                        html.Div(
                                            [
                                                html.Div(
                                                    dcc.Dropdown(
                                                        id="path-via-filter-2",
                                                        options=[],
                                                        value=None,
                                                        placeholder="Via 2nd node (optional: node, @pathway, @gene)...",
                                                        clearable=True,
                                                    ),
                                                    className="flex-grow-1",
                                                    style={"minWidth": "0"},
                                                ),
                                                dbc.Button(
                                                    html.I(className="bi bi-x-lg"),
                                                    id="path-via-remove-btn",
                                                    color="light",
                                                    outline=True,
                                                    size="sm",
                                                    title="Remove second Via filter",
                                                    className="px-2",
                                                    style={"flexShrink": 0},
                                                ),
                                            ],
                                            className="d-flex gap-1 align-items-center mb-1",
                                        ),
                                        html.Div(
                                            [
                                                html.Span("Via order", className="small text-muted me-2"),
                                                dbc.RadioItems(
                                                    id="path-via-order",
                                                    options=[
                                                        {"label": "In order (1 → 2)", "value": "ordered"},
                                                        {"label": "Any order", "value": "any"},
                                                    ],
                                                    value="ordered",
                                                    inline=True,
                                                    className="small mb-0",
                                                    inputClassName="me-1",
                                                    labelClassName="small me-2 mb-0",
                                                ),
                                            ],
                                            className="d-flex align-items-center flex-wrap mb-1 ps-1",
                                        ),
                                    ],
                                    id="path-via2-container",
                                    style={"display": "none"},
                                    className="mb-1",
                                ),
                            ],
                            className="mb-2",
                        ),
                        dbc.RadioItems(
                            id="path-hop-mode",
                            options=[
                                {"label": "Total hops", "value": "total"},
                                {"label": "Hops per segment", "value": "segment"},
                            ],
                            value="total",
                            inline=True,
                            className="small mb-1",
                            style={"display": "none"},
                        ),
                        html.Div(id="path-hop-summary", className="small text-muted"),
                        html.Div(
                            [
                                html.Span("Max hops", id="path-hop-label", className="small me-1"),
                                dbc.Tooltip(
                                    "One hop is one edge. Total hops limits the entire route. "
                                    "Hops per segment applies the same limit separately between each pair of stops.",
                                    target="path-hop-label",
                                ),
                                dcc.Dropdown(
                                    id="path-max-hops",
                                    options=[
                                        {"label": "2 hops", "value": 2},
                                        {"label": "3 hops", "value": 3},
                                        {"label": "4 hops", "value": 4},
                                        {"label": "5 hops", "value": 5},
                                    ],
                                    value=3,
                                    clearable=False,
                                    searchable=False,
                                    style={"width": "96px"},
                                ),
                                dbc.Switch(
                                    id="path-strict-direction",
                                    label="Follow arrows",
                                    value=True,
                                    className="small mb-0 ms-2",
                                ),
                                dbc.Tooltip(
                                    "When on, rejects paths that go backwards against a directional relation arrow (B → A). "
                                    "Symmetric and co-mention edges remain eligible. Paths with directional quotes rank higher.",
                                    target="path-strict-direction",
                                    placement="top",
                                ),
                            ],
                            className="d-flex align-items-center flex-wrap gap-1 mb-2",
                        ),
                        dbc.Switch(
                            id="path-exclude-generic",
                            label="Exclude generic intermediates",
                            value=True,
                            className="small mb-2",
                        ),
                        dbc.Tooltip(
                            "Skip broad terms such as cancer, inflammation and clinical descriptors like severity or onset between Start and End. "
                            "Turn off to allow them, including for Via filters. Generic hosts remain excluded.",
                            target="path-exclude-generic",
                            placement="top",
                        ),
                        html.Div(
                            [
                                html.Span("Rank by", className="small text-nowrap"),
                                html.Button(
                                    html.I(className="bi bi-info-circle"),
                                    id="path-rank-info",
                                    type="button",
                                    className="border-0 bg-transparent text-secondary px-1 py-0",
                                    **{"aria-label": "How are paths ranked?"},
                                ),
                                dbc.Popover(
                                    [
                                        dbc.PopoverHeader("How are paths ranked?"),
                                        dbc.PopoverBody([
                                            html.Div([
                                                html.Strong(label, className="d-block"),
                                                description,
                                            ], className="mb-2")
                                            for label, description in [
                                                ("Question + evidence",
                                                 "Ranks by evidence tier first, then matches question terms "
                                                 "to intermediate nodes and paper titles."),
                                                ("Balanced",
                                                 "Weighs paper support, quoted evidence, edge direction "
                                                 "and path length."),
                                                ("High Impact (Citations)",
                                                 "Adds weight to steps whose supporting papers have more "
                                                 "citations in total."),
                                                ("Recent (Newest Years)",
                                                 "Favors steps with a newer supporting paper."),
                                            ]
                                        ] + [html.Small(
                                            "A high rank does not establish causality.",
                                            className="text-muted",
                                        )]),
                                    ],
                                    target="path-rank-info",
                                    trigger="legacy",
                                    placement="right",
                                ),
                                dcc.Dropdown(
                                    id="path-rank-mode",
                                    options=[
                                        {"label": "Question + evidence", "value": "question"},
                                        {"label": "Balanced", "value": "balanced"},
                                        {"label": "High Impact (Citations)", "value": "impact"},
                                        {"label": "Recent (Newest Years)", "value": "recent"},
                                    ],
                                    value="question",
                                    clearable=False,
                                    searchable=False,
                                    className="flex-grow-1",
                                    style={"minWidth": "160px"},
                                ),
                            ],
                            className="d-flex align-items-center gap-1 mb-2",
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    [html.I(className="bi bi-signpost-split me-1"), "Find Paths"],
                                    id="path-find-btn",
                                    color="primary",
                                    size="sm",
                                    className="flex-grow-1",
                                ),
                                dbc.Button(
                                    "Clear",
                                    id="path-clear-btn",
                                    color="light",
                                    outline=True,
                                    size="sm",
                                    title="Clear path highlight and automatically remove unpinned temporary nodes/edges",
                                ),
                                dbc.Button(
                                    [html.I(className="bi bi-pin-angle me-1"), "Pin"],
                                    id="path-keep-btn",
                                    color="outline-success",
                                    size="sm",
                                    disabled=True,
                                    style={"display": "none"},
                                    title="Pin newly discovered temporary path nodes into the current network so Clear keeps them instead of removing them",
                                ),
                            ],
                            className="d-flex gap-1",
                        ),
                        discovery,
                        html.Div(
                            id="path-search-status",
                            className="small mt-2",
                            style={"whiteSpace": "pre-line"},
                        ),
                        html.Div(id="question-bridges"),
                    ],
                    className="path-search-box p-2 rounded mt-1",
                ),
            ],
            id="explore-paths-pane",
        ),
        html.Div(
            [
                generate_param_title(
                    "Highlight Nodes",
                    "Highlight nodes by name, ID, or aliases on the current network.\n"
                    "Syntax examples:\n"
                    "  nrf2              Highlight matching nodes & neighbors\n"
                    "  @Gene             Highlight all Gene nodes\n"
                    '  @Gene:mi          Gene nodes containing "mi"\n'
                    "  hypoxia -> nrf2   Directed paths (or use Path Finder tab)\n\n"
                    "Clear this box to restore normal view.",
                ),
                dbc.Input(
                    id="graph-node-search",
                    type="text",
                    placeholder="Highlight node or @Type (e.g. nrf2, @Gene:mi)...",
                ),
                html.Div(
                    id="search-full-graph-hint",
                    className="mt-1",
                ),
                html.Div(
                    id="search-bridge-status",
                    className="small text-muted mt-2",
                    style={"whiteSpace": "pre-line"},
                ),
            ],
            id="explore-search-pane",
            style={"display": "none"},
        ),
        html.Div("View & Arrange", className="graph-subhead"),
        html.Div(
            [
                dbc.Switch(
                    id="isolate-subnetwork-toggle",
                    label="Isolate focus: hide everything outside focus",
                    value=False,
                    className="small mb-1",
                ),
                html.Div(
                    id="isolate-subnetwork-status",
                    className="small text-warning mb-1",
                ),
            ],
            className="graph-switch-group",
        ),
        html.Div(
            [
                graph_layout,
                dbc.Button(
                    [html.I(className="bi bi-diagram-3-fill me-1"), "Arrange"],
                    id="arrange-toggle-btn",
                    color="outline-primary",
                    size="sm",
                    className="arrange-toggle",
                    title="Arrange the highlighted nodes (or the whole view) with the chosen layout; "
                    "choosing another layout re-arranges them. Click again to put the nodes back.",
                ),
                dbc.Button(
                    [html.I(className="bi bi-arrows-fullscreen me-1"), "Spread"],
                    id="graph-unclutter-btn",
                    color="outline-secondary",
                    size="sm",
                    title="Untangle & spread out nodes (fresh randomized fCoSE with hub-aware spacing & overlap removal)",
                    style={"flexShrink": 0},
                ),
                dbc.Button(
                    html.I(className="bi bi-arrow-counterclockwise"),
                    id="graph-reset-view-btn",
                    color="secondary",
                    outline=True,
                    size="sm",
                    title="Reset Graph View — restore baseline topology, positions, and zoom",
                    style={"flexShrink": 0},
                ),
            ],
            className="d-flex flex-wrap gap-1 align-items-center arrange-row mt-2",
        ),
    ],
    is_open=True,
)

filter_section = _graph_section(
    "graph-section-filter",
    "bi-funnel",
    "Filter",
    "relations, node types, strength",
    [
        html.Div(
            [
                generate_param_title(
                    "Relationship Types",
                    "Click a category to show or hide its edges. "
                    "Use Causal Only (above) to keep just the directional categories.",
                ),
                html.Div(
                    [
                                html.Div(
                                    [
                                        html.Button(
                                            [html.I(className="bi bi-arrow-up-circle me-1"), "Activation"],
                                            id="btn-rel-cat-activation",
                                            className="btn btn-sm rel-cat-btn cat-activation active me-1 mb-1 px-2 py-0",
                                            title="Toggle Activation / Promotion category (activates, promotes, upregulates, induces...)",
                                            **{"data-cat": "activation"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-slash-circle me-1"), "Inhibition"],
                                            id="btn-rel-cat-inhibition",
                                            className="btn btn-sm rel-cat-btn cat-inhibition active me-1 mb-1 px-2 py-0",
                                            title="Toggle Inhibition / Suppression category (inhibits, suppresses, downregulates, blocks...)",
                                            **{"data-cat": "inhibition"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-gear me-1"), "Regulation"],
                                            id="btn-rel-cat-regulation",
                                            className="btn btn-sm rel-cat-btn cat-regulation active me-1 mb-1 px-2 py-0",
                                            title="Toggle Regulation / Modification category (regulates, modifies, targets, expresses...)",
                                            **{"data-cat": "regulation"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-heart-pulse me-1"), "Treatment"],
                                            id="btn-rel-cat-treatment",
                                            className="btn btn-sm rel-cat-btn cat-treatment active me-1 mb-1 px-2 py-0",
                                            title="Toggle Treatment / Pathology category (treats, prevents, causes, triggers...)",
                                            **{"data-cat": "treatment"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-bezier2 me-1"), "Association"],
                                            id="btn-rel-cat-interaction",
                                            className="btn btn-sm rel-cat-btn cat-interaction active me-1 mb-1 px-2 py-0",
                                            title="Toggle Association / Interaction category (associated_with, interacts_with, binds_to...)",
                                            **{"data-cat": "interaction"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-file-text me-1"), "Co-mention"],
                                            id="btn-rel-cat-cooccurrence",
                                            className="btn btn-sm rel-cat-btn cat-cooccurrence active me-1 mb-1 px-2 py-0",
                                            title="Toggle Co-mention and other edges (co-mention, node, community)",
                                            **{"data-cat": "cooccurrence"},
                                        ),
                                        html.Button(
                                            [html.I(className="bi bi-lightning-charge-fill me-1"), "Directional / Intervention"],
                                            id="quick-causal-edges-btn",
                                            className="btn btn-sm arrange-toggle causal-chip me-1 mb-1 px-2 py-0",
                                            title="Show only edges with directional / intervention relations (activates, inhibits, regulates, treats…); "
                                            "note that individual directional edges do not automatically prove an entire multi-hop chain. Click again to show all.",
                                        ),
                                    ],
                                    className="d-flex flex-wrap gap-1 mb-1",
                                ),
                        html.Div(
                            [
                                html.A(
                                    "Show all",
                                    id="rel-select-all-btn",
                                    href="#",
                                    className="small rel-link me-3 fw-bold",
                                ),
                                html.A(
                                    "Hide all",
                                    id="rel-clear-all-btn",
                                    href="#",
                                    className="small rel-link",
                                ),
                            ],
                            className="d-flex align-items-center mb-1",
                        ),
                    ],
                    className="rel-type-toggles-wrapper mb-2",
                ),
                html.Details(
                    [
                        html.Summary(
                            "Individual relation types",
                            className="small text-muted fw-bold mb-1",
                            style={"cursor": "pointer"},
                        ),
                        dbc.Checklist(
                            id="graph-visible-edge-types",
                            options=EDGE_TYPE_OPTIONS,
                            value=[option["value"] for option in EDGE_TYPE_OPTIONS],
                            inline=True,
                            className="small mt-1 specific-edge-types-checklist",
                        ),
                    ],
                    open=False,
                    className="border rounded p-2 relation-types-box",
                ),
            ],
            className="param",
        ),
        html.Div(
            [
                generate_param_title(
                    "Node Types",
                    "Choose which node types remain visible in the graph.",
                ),
                dbc.Checklist(
                    id="graph-visible-node-types",
                    options=NODE_TYPE_OPTIONS,
                    value=[option["value"] for option in NODE_TYPE_OPTIONS],
                    inline=True,
                ),
            ],
            className="param",
        ),
        html.Details(
            [
                html.Summary(
                    "Strength, Degree & Timeline",
                    className="small fw-bold mb-1",
                    style={"cursor": "pointer"},
                ),
                minimal_degree,
                html.Div(
                    [
                        generate_param_title(
                            "Edge Strength",
                            "Hide the weakest edges on screen; the slider sets the share to hide.\n"
                            "Semantic (LLM-extracted) edges are ranked by an evidence-strength score "
                            "that combines:\n"
                            "  • Paper support (40%): how many papers report the relation\n"
                            "  • LLM confidence (30%), rescaled to the range models actually use\n"
                            "  • Agreement (15%): share of the edge's papers reporting the same relation\n"
                            "  • Specificity (15%): directional relations rank above 'associated with'\n"
                            "Co-occurrence edges are ranked by their weight (frequency or NPMI).\n"
                            "Each kind loses the same share of its edges on screen (e.g. in the question "
                            "focus view), so 25% hides a quarter of what you see. "
                            "Nodes left without visible edges are hidden.",
                        ),
                        dcc.Slider(
                            id="confidence-threshold",
                            min=0,
                            max=0.9,
                            step=0.05,
                            value=0.0,
                            marks={0: "Show all", 0.25: "25%", 0.5: "50%", 0.75: "75%", 0.9: "90%"},
                            updatemode="drag",
                        ),
                        html.Div(
                            id="confidence-threshold-status",
                            className="small mt-1",
                            style={"opacity": 0.85},
                        ),
                    ],
                    className="param",
                    id="confidence-threshold-wrapper",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Timeline & Citation Focus",
                            "Filter or color edges using PubMed publication years and NIH iCite citation counts.\n"
                            "• All: Show every edge\n"
                            "• Emerging (≤3 yrs): Keep only edges backed by papers from the last 3 years\n"
                            "• High-Impact (≥20 cites): Keep only edges backed by ≥20 total citations\n"
                            "• Color by recency & impact: Warm red = recent breakthroughs, cool blue = older classics; thicker = higher annualized impact",
                        ),
                        dbc.RadioItems(
                            id="graph-timeline-mode",
                            options=[
                                {"label": "All", "value": "all"},
                                {"label": "Emerging (≤3 yrs)", "value": "emerging"},
                                {"label": "High-Impact (≥20 cites)", "value": "high_impact"},
                            ],
                            value="all",
                            inline=True,
                            className="small mb-2",
                        ),
                        html.Div(
                            [
                                html.Div("Publication Year Range", className="small fw-semibold mb-1"),
                                dcc.RangeSlider(
                                    id="graph-year-range",
                                    min=2000,
                                    max=2026,
                                    step=1,
                                    value=[2000, 2026],
                                    marks={2000: "2000", 2013: "2013", 2026: "2026"},
                                    tooltip={"placement": "bottom", "always_visible": False},
                                    updatemode="drag",
                                    disabled=True,
                                ),
                                html.Div(
                                    id="graph-year-range-status",
                                    className="small mt-1 mb-2",
                                    style={"opacity": 0.85},
                                ),
                            ],
                        ),
                        dbc.Switch(
                            id="edge-recency-color-toggle",
                            label="Color & scale edges by recency & citation impact",
                            value=False,
                            className="small mb-0",
                        ),
                    ],
                    className="param",
                ),
                edge_weight_cutoff,
            ],
            open=False,
            className="border rounded p-2 mt-2 relation-types-box",
        ),
    ],
    is_open=True,
)

layout_section = _graph_section(
    "graph-section-layout",
    "bi-bounding-box",
    "Display & Expand",
    "expand network, labels, communities",
    [
        html.Div(
            [core_connect],
            id="graph-section-expand",
            className="param",
        ),
        html.Div(
            [
                dbc.Checklist(
                    options=[
                        {"label": "Show Edge Labels", "value": "show_edge_labels"},
                    ],
                    switch=True,
                    id="edge-label-toggle",
                    value=["show_edge_labels"],
                ),
            ],
            className="param",
        ),
        # Settings few people change.
        html.Details(
            [
                html.Summary("Advanced", className="small fw-bold mb-1", style={"cursor": "pointer"}),
                dbc.Checklist(
                    options=[
                        {"label": "Show Communities (group nodes into detected communities)",
                         "value": "community"},
                    ],
                    switch=True,
                    id="cy-params",
                    value=[],
                    className="small",
                ),
                html.Div(id="community-toggle-status", className="small text-muted mt-1"),
                fcose_repulsion,
                html.Hr(className="my-2"),
                html.Div(
                    [
                        html.Div(
                            [
                                html.Span("Possible duplicates", className="small fw-semibold"),
                                html.Span(id="possible-duplicates-count", className="badge bg-light text-secondary border ms-1"),
                            ],
                            className="d-flex align-items-center mb-1",
                        ),
                        html.Div(
                            "Review likely unmerged concepts before merging manually.",
                            className="text-muted",
                            style={"fontSize": "0.72rem"},
                        ),
                        html.Div(id="possible-duplicates-status", className="small text-success mt-1"),
                        html.Div(id="possible-duplicates-list", className="mt-1"),
                    ],
                    id="possible-duplicates-panel",
                ),
            ],
            className="border rounded p-2 advanced-box",
        ),
    ],
)

export_section = _graph_section(
    "graph-section-export",
    "bi-download",
    "Export",
    "HTML, XGMML, PubTator, RIS, .pkl",
    [export_buttons],
)

graph_settings_panel = html.Div(
    [
        network_stats_bar,
        provenance_section,
        find_focus_section,
        filter_section,
        layout_section,
        export_section,
    ],
    id="graph-settings-panel",
    style=display.hidden_panel,
)

# Store to hold total statistics
total_stats_store = dcc.Store(id="total-stats", data={"articles": 0, "nodes": 0, "edges": 0})
# Raw ids of the nodes on the canvas: in Question focus, nodes the user added are
# kept when a filter change rebuilds the view.
focus_shown_nodes_store = dcc.Store(id="focus-shown-nodes", data=[])

sidebar_toggle = dbc.Tabs(
    [
        dbc.Tab(
            label="Search",
            tab_id="search",
            label_class_name="tab-icon tab-icon-search",
            label_style={"cursor": "pointer"},
            active_label_style={
                "color": "#1f0737",
                "fontWeight": "bold",
                "backgroundColor": "white",
            },
        ),
        dbc.Tab(
            label="Graph",
            tab_id="graph",
            label_class_name="tab-icon tab-icon-graph",
            label_style={"cursor": "pointer"},
            active_label_style={
                "color": "#1f0737",
                "fontWeight": "bold",
                "backgroundColor": "white",
            },
        ),
    ],
    id="sidebar-panel-toggle",
    active_tab="search",
    className="flex-grow-1",  # Take available space
    persistence=True,
    persistence_type="session",
)

# Header row containing tabs, settings trigger, and collapse button in one clean row
header_row = html.Div(
    [
        sidebar_toggle,
        html.Div(
            [
                advanced_settings,
                dbc.Button(
                    html.I(className="bi bi-chevron-double-left"),
                    id="sidebar-inline-collapse-btn",
                    color="light",
                    size="sm",
                    className="sidebar-inline-collapse-btn",
                    title="Collapse sidebar to slim icon rail",
                ),
            ],
            className="sidebar-header-actions d-flex align-items-center gap-1 ms-2 flex-shrink-0",
        ),
    ],
    className="sidebar-header-bar d-flex align-items-center mb-3",
)

sidebar_mini_rail = html.Div(
    [
        dbc.Button(
            html.I(className="bi bi-chevron-double-right"),
            id="sidebar-rail-expand-btn",
            color="light",
            size="sm",
            className="rail-btn",
            title="Expand sidebar",
        ),
        html.Div(className="rail-divider"),
        html.Button(
            html.I(className="bi bi-search"),
            type="button",
            className="btn rail-btn rail-tab-btn",
            title="Search & Pipeline",
            **{"data-rail-tab": "search"},
        ),
        html.Button(
            html.I(className="bi bi-diagram-3"),
            type="button",
            className="btn rail-btn rail-tab-btn",
            title="Graph Controls & Path Search",
            **{"data-rail-tab": "graph"},
        ),
        html.Button(
            html.I(className="bi bi-chat-dots"),
            type="button",
            className="btn rail-btn rail-tab-btn",
            title="NEXIA",
            id="expand-chat-btn",
        ),
        html.Div(className="rail-divider"),
        dbc.Button(
            html.I(className="bi bi-gear"),
            id="sidebar-rail-settings-btn",
            color="light",
            size="sm",
            className="rail-btn",
            title="Advanced Settings",
        ),
        html.Span("V2.7", className="rail-version-pill"),
    ],
    id="sidebar-mini-rail",
)

sidebar = html.Div(
    [
        sidebar_mini_rail,
        html.Div(className="sidebar-resizer", id="sidebar-resizer", title="Drag to resize sidebar"),
        header_row,
        search_panel,
        graph_settings_panel,
        total_stats_store,
        focus_shown_nodes_store,
        dcc.Store(id="search-history-store", storage_type="local", data=[]),
    ],
    className="sidebar",
    id="sidebar-container",
)
