from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.advanced_settings import advanced_settings
from webapp.components.chat import chat_panel
from webapp.components.graph_tools import (
    core_connect,
    edge_weight_cutoff,
    graph_layout,
    minimal_degree,
)
from webapp.components.utils import (
    generate_param_title,
    icon_download,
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
                    style={"width": "200px"},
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
                            "🤖 AI Search",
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
        html.Div(id="search-history-panel"),
        # --- Collapsible: Search Options ---
        html.Div(
            dbc.Button(
                [
                    html.I(
                        className="bi bi-chevron-down collapse-chevron me-2",
                        id="search-options-chevron",
                    ),
                    "Search Options",
                ],
                id="search-options-toggle-btn",
                className="collapse-section-btn",
            ),
            className="param py-1",
        ),
        dbc.Collapse(
            [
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
                                        "Fetch Citation Counts: Fetch citation counts from OpenCitations for all articles"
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
                            value=["use_mesh"],
                            switch=True,
                            inline=True,
                            style={"fontSize": "0.76rem"},
                        ),
                    ],
                    className="param",
                ),
            ],
            id="search-options-collapse",
            is_open=True,
        ),
    ],
    id="api-wrapper",
)


network_params = html.Div(
    [
        # --- Collapsible: Advanced Network Options ---
        html.Div(
            dbc.Button(
                [
                    html.I(
                        className="bi bi-chevron-down collapse-chevron me-2",
                        id="network-options-chevron",
                    ),
                    "Advanced Network Options",
                ],
                id="network-options-toggle-btn",
                className="collapse-section-btn",
            ),
            className="param py-1",
        ),
        dbc.Collapse(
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
                            style={"width": "200px"},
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
                                "to produce graph-grounded causal reasoning. Adds ~2-3s per article; progress "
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
                            style={"width": "250px"},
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
                            value="freq",
                            style={"width": "200px"},
                        ),
                    ],
                    className="param",
                ),
            ],
            id="network-options-collapse",
            is_open=False,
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
                        html.H5("Progress", className="mb-3"),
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
                                    className="bi bi-arrow-repeat spin me-2 text-primary",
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
                    "Submit",
                    id="submit-button",
                    color="primary",
                    size="lg",
                    className="mb-2",
                    style={"borderRadius": "8px", "flex": "2"},
                ),
                dbc.Button(
                    "Reset",
                    id="reset-button",
                    color="danger",
                    size="lg",
                    className="mb-2",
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
            "Export",
            (
                "HTML/XGMML: Browser previews or Cytoscape import (preserves full network depth).\n"
                "PubTator: Original annotation file for re-analysis.\n"
                "RIS (EndNote): Full bibliographic metadata (authors, journal, DOI) for citation management.\n"
                "Graph (.pkl): Complete analysis state (including semantic results) for instant restoration."
            ),
        ),
        html.Div(
            [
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

search_panel = html.Div(
    [
        api_or_file,
        api_params,
        pubtator_file,
        graph_file,
        network_params,
        progress,
    ],
    id="search-panel",
)

graph_settings_panel = html.Div(
    [
        # Network Statistics Summary Card
        dbc.Card(
            [
                dbc.CardBody(
                    [
                        html.Div(
                            [
                                html.H5("Network Statistics", className="mb-0 text-center"),
                                html.Span(
                                    [
                                        html.I(
                                            className="bi bi-info-circle ms-2 text-muted",
                                            id="network-stats-info",
                                            style={"cursor": "pointer", "fontSize": "0.8rem"},
                                        ),
                                        dbc.Tooltip(
                                            "This count represents unique PMIDs linked to explicit relationships (edges) in the current graph. "
                                            "It may be smaller than the Chat panel count because it excludes isolated nodes without edges.",
                                            target="network-stats-info",
                                            placement="bottom",
                                        ),
                                    ]
                                ),
                            ],
                            className="d-flex align-items-center justify-content-center mb-3",
                        ),
                        dbc.Row(
                            [
                                # Articles count
                                dbc.Col(
                                    html.Div(
                                        [
                                            html.Div(
                                                [
                                                    html.Span("📄", className="me-1", style={"fontSize": "1.2rem"}),
                                                    html.H4("0", id="stat-articles", className="d-inline mb-0 fw-bold"),
                                                ],
                                                className="d-flex align-items-center justify-content-center",
                                            ),
                                            html.Small("Articles", className="text-muted d-block", style={"fontSize": "0.78rem"}),
                                        ],
                                        className="text-center",
                                    ),
                                    width=4,
                                ),
                                # Nodes count
                                dbc.Col(
                                    html.Div(
                                        [
                                            html.Div(
                                                [
                                                    html.Span("🔵", className="me-1", style={"fontSize": "1.1rem"}),
                                                    html.H4("0", id="stat-nodes", className="d-inline mb-0 fw-bold"),
                                                ],
                                                className="d-flex align-items-center justify-content-center",
                                            ),
                                            html.Small("Nodes", className="text-muted d-block", style={"fontSize": "0.78rem"}),
                                        ],
                                        className="text-center border-start border-end",
                                    ),
                                    width=4,
                                ),
                                # Edges count
                                dbc.Col(
                                    html.Div(
                                        [
                                            html.Div(
                                                [
                                                    html.Span("🔗", className="me-1", style={"fontSize": "1.1rem"}),
                                                    html.H4("0", id="stat-edges", className="d-inline mb-0 fw-bold"),
                                                ],
                                                className="d-flex align-items-center justify-content-center",
                                            ),
                                            html.Small("Edges", className="text-muted d-block", style={"fontSize": "0.78rem"}),
                                        ],
                                        className="text-center",
                                    ),
                                    width=4,
                                ),
                            ],
                            className="g-0 align-items-center justify-content-center",
                        ),
                    ],
                    className="p-3",
                )
            ],
            className="shadow-sm mb-3",
            style={"backgroundColor": "rgba(255, 255, 255, 0.1)"},
        ),
        export_buttons,
        html.Div(
            [
                generate_param_title(
                    "Search Nodes",
                    "Search nodes by name, ID, or aliases (comma-separated for multi-query).\n"
                    "Matches are automatically highlighted and recalled onto the canvas.\n\n"
                    "Syntax examples:\n"
                    "  @Gene           Highlight all Gene nodes\n"
                    '  @Gene:gut       Gene nodes containing "gut"\n'
                    '  gut, @Gene      Find paths between "gut" and top Gene nodes\n\n'
                    "Visual indicator:\n"
                    "  Orange outline = Search Anchor\n"
                    "  Green outline = Intermediate Path node\n"
                    "  Purple outline = @Type filtered node",
                ),
                dbc.Input(
                    id="graph-node-search",
                    type="text",
                    placeholder="Enter node names, e.g. TP53, BRAF or gut, @Gene...",
                ),
                dbc.Button(
                    [html.I(className="bi bi-diagram-3-fill me-1"), "Re-layout Subnetwork"],
                    id="relayout-subnetwork-btn",
                    color="outline-primary",
                    size="sm",
                    className="w-100 mt-2",
                    title="Rearrange highlighted subnetwork nodes using the selected Graph Layout",
                ),
            ],
            className="param",
        ),
        core_connect,
        html.Div(
            dbc.Button(
                [
                    html.I(
                        className="bi bi-chevron-down collapse-chevron me-2",
                        id="display-filters-chevron",
                    ),
                    "Display Filters",
                ],
                id="display-filters-toggle-btn",
                className="collapse-section-btn",
            ),
            className="param py-1",
        ),
        dbc.Collapse(
            [
                minimal_degree,
                edge_weight_cutoff,
                html.Div(
                    [
                        generate_param_title(
                            "Edge Confidence Threshold",
                            "Only show semantic edges with confidence score above this value. "
                            "Higher values prioritize precision, while lower values increase recall.",
                        ),
                        dcc.Slider(
                            id="confidence-threshold",
                            min=0,
                            max=1,
                            step=0.05,
                            value=0.0,
                            marks={0: "0.0", 0.5: "0.5", 1.0: "1.0"},
                            tooltip={"placement": "bottom", "always_visible": True},
                            updatemode="drag",
                        ),
                    ],
                    className="param",
                    id="confidence-threshold-wrapper",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Visible Relationship Types",
                            "Filter visible graph edges by biological relationship type (Activation, Inhibition, Regulation, etc.).",
                        ),
                        html.Div(
                            [
                                html.Span(
                                    "Category Toggles:",
                                    className="small text-muted fw-bold d-block mb-1",
                                ),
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
                                    ],
                                    className="d-flex flex-wrap gap-1 mb-1",
                                ),
                                html.Div(
                                    [
                                        html.A(
                                            "Select All",
                                            id="rel-select-all-btn",
                                            href="#",
                                            className="small text-primary me-3 text-decoration-none fw-bold",
                                        ),
                                        html.A(
                                            "Clear All",
                                            id="rel-clear-all-btn",
                                            href="#",
                                            className="small text-muted text-decoration-none",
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
                                    "Fine-tune Specific Relation Types",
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
                            className="border rounded p-2 bg-light bg-opacity-25",
                        ),
                    ],
                    className="param",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Visible Node Types",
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
            ],
            id="display-filters-collapse",
            is_open=True,
        ),
        html.Div(
            [
                generate_param_title(
                    "Network Display & Layout",
                    "Community: Group nodes into communities for better visualization\n"
                    "Edge Labels: Toggle text labels directly on relationships\n"
                    "Node Repulsion: Push nodes apart to avoid overlap",
                ),
                dbc.Checklist(
                    options=[
                        {"label": "Show Communities", "value": "community"},
                    ],
                    switch=True,
                    id="cy-params",
                    value=[],
                ),
                dbc.Checklist(
                    options=[
                        {"label": "Show Edge Labels", "value": "show_edge_labels"},
                    ],
                    switch=True,
                    id="edge-label-toggle",
                    value=["show_edge_labels"],
                    className="mt-1",
                ),
                html.Div(id="community-toggle-status", className="small text-muted mt-1"),
            ],
            className="param",
        ),
        graph_layout,
        html.Div(
            [
                dbc.Button(
                    "Reset Graph View",
                    id="graph-reset-view-btn",
                    color="secondary",
                    outline=True,
                    className="w-100",
                ),
            ],
            className="param",
        ),
    ],
    id="graph-settings-panel",
    style=display.hidden_panel,
)

# Store to hold total statistics
total_stats_store = dcc.Store(id="total-stats", data={"articles": 0, "nodes": 0, "edges": 0})

sidebar_toggle = dbc.Tabs(
    [
        dbc.Tab(
            label="🔍 Search",
            tab_id="search",
            label_style={"cursor": "pointer", "color": "black"},
            active_label_style={
                "color": "black",
                "fontWeight": "bold",
                "backgroundColor": "white",
            },
        ),
        dbc.Tab(
            label="🕸️ Graph",
            tab_id="graph",
            label_style={"cursor": "pointer", "color": "black"},
            active_label_style={
                "color": "black",
                "fontWeight": "bold",
                "backgroundColor": "white",
            },
        ),
        dbc.Tab(
            label="💬 Chat",
            tab_id="chat",
            tab_class_name="chat-tab",
            label_style={"cursor": "pointer", "color": "black"},
            active_label_style={
                "color": "#0d9488",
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

# Header row containing tabs and settings
header_row = html.Div(
    [
        sidebar_toggle,
        html.Div(
            [
                html.Small("v1.10.1", className="text-muted", style={"fontSize": "0.7rem"}),
                advanced_settings,
            ],
            className="d-flex flex-column align-items-center ms-auto",
        ),
    ],
    className="d-flex align-items-center mb-3",
)

sidebar = html.Div(
    [
        header_row,
        search_panel,
        graph_settings_panel,
        chat_panel,
        total_stats_store,
        dcc.Store(id="search-history-store", storage_type="local", data=[]),
        dcc.Store(id="search-options-open-store", storage_type="local", data=True),
        dcc.Store(id="network-options-open-store", storage_type="local", data=False),
        dcc.Store(id="display-filters-open-store", storage_type="local", data=False),
    ],
    className="sidebar",
    id="sidebar-container",
)
