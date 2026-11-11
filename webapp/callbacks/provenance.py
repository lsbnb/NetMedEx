"""Graph tab "Data Source" section: how the open graph was built."""

from __future__ import annotations

import logging
import os

from dash import Input, Output, html

from netmedex.provenance import get_provenance, provenance_rows, provenance_text
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.utils import SessionPathError, resolve_session_savepath

logger = logging.getLogger(__name__)

EMPTY_MESSAGE = "Open a graph to see how it was built."


def render_provenance(record: dict) -> list:
    rows = provenance_rows(record)
    children = []
    if record.get("legacy"):
        children.append(
            html.Div(
                "Built before NetMedEx recorded build settings; only the fields below are known. "
                "Rebuild the graph to record the full settings.",
                className="graph-provenance-note",
            )
        )
    children.append(
        html.Dl(
            [item for label, value in rows for item in (html.Dt(label), html.Dd(value))],
            className="graph-provenance-list",
        )
    )
    return children


def callbacks(app):
    @app.callback(
        Output("graph-provenance-body", "children"),
        Output("graph-provenance-text", "children"),
        Input("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def show_provenance(session_data):
        try:
            savepath = resolve_session_savepath(session_data)
        except SessionPathError:
            return EMPTY_MESSAGE, ""
        graph_path = savepath.get("graph")
        if not graph_path or not os.path.exists(graph_path):
            return EMPTY_MESSAGE, ""
        try:
            graph = load_graph_cached(graph_path)
        except Exception as exc:  # unreadable graph: keep the panel usable
            logger.warning("Could not read graph provenance from %s: %s", graph_path, exc)
            return EMPTY_MESSAGE, ""
        record = get_provenance(graph.graph, graph)
        return render_provenance(record), provenance_text(record)
