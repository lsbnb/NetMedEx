from __future__ import annotations

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from webapp.utils import display


def generate_query_component(hidden=False, ai_enabled=False, value=None):
    if ai_enabled:
        placeholder = (
            "Ask a question (e.g., 'How does Icariin regulate osteoblasts?') for AI translation..."
        )
    else:
        placeholder = "Enter keywords (e.g., 'COVID-19 AND PON1')..."
    return html.Div(
        [
            html.H5("Query"),
            dbc.Textarea(
                placeholder=placeholder,
                value=value,
                id="data-input",
                style={"width": "100%", "minHeight": "120px", "resize": "vertical"},
                className="form-control",
            ),
        ],
        hidden=hidden,
    )


def generate_pmid_component(hidden=False):
    return html.Div(
        [
            html.H5("PMID"),
            dbc.Textarea(
                placeholder="ex: 33422831,33849366\nor paste a list of PMIDs...",
                id="data-input",
                style={"width": "100%", "minHeight": "100px", "resize": "vertical"},
                className="form-control",
            ),
        ],
        hidden=hidden,
    )


def generate_pmid_file_component(hidden=False):
    return html.Div(
        [
            html.H5("PMID File"),
            dcc.Upload(
                id="pmid-file-data",
                children=html.Div(
                    ["Drag and Drop or ", html.A("Select Files", className="hyperlink")],
                    className="upload-box form-control",
                    id="pmid-file-upload-trigger",
                ),
                style={"width": "100%"},
            ),
            html.Div(id="output-data-upload"),
        ],
        hidden=hidden,
    )


def generate_gene_list_component(hidden=False):
    return html.Div(
        [
            html.H5("Gene List"),
            dbc.Textarea(
                placeholder="ex:\nTP53\nBRCA1\nEGFR\nor paste a list of genes separated by commas or newlines...",
                id="data-input",
                style={"width": "100%", "minHeight": "120px", "resize": "vertical"},
                className="form-control",
            ),
        ],
        hidden=hidden,
    )


def callbacks(app):
    @app.callback(
        Output("api-wrapper", "style"),
        Output("pubtator-file-wrapper", "style"),
        Output("graph-file-wrapper", "style"),
        # Sort / MeSH / full-text options only apply to a PubTator3 API search.
        Output("search-section-options", "style"),
        Input("api-toggle-items", "value"),
        prevent_initial_call=True,
    )
    def update_api_toggle(api_toggle):
        if api_toggle == "file":
            return display.none, display.block, display.none, display.none
        elif api_toggle == "graph_file":
            return display.none, display.none, display.block, display.none
        # "api" and fallback
        return display.block, display.none, display.none, display.block

    @app.callback(
        Output("input-type", "children"),
        Input("input-type-selection", "value"),
        Input("ai-search-toggle", "value"),
        State("data-input", "value"),
    )
    def update_input_type(input_type, ai_enabled, current_value):
        if input_type == "query":
            return [
                generate_query_component(hidden=False, ai_enabled=ai_enabled, value=current_value),
                generate_pmid_file_component(hidden=True),
            ]
        elif input_type == "gene_list":
            return [
                generate_gene_list_component(hidden=False),
                generate_pmid_file_component(hidden=True),
            ]
        elif input_type == "pmids":
            return [
                generate_pmid_component(hidden=False),
                generate_pmid_file_component(hidden=True),
            ]
        elif input_type == "pmid_file":
            return [
                generate_query_component(hidden=True, ai_enabled=ai_enabled),
                generate_pmid_file_component(hidden=False),
            ]
