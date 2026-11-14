"""Search History panel: reopen, re-run or delete earlier searches.

Entries live in the browser (``search-history-store``, localStorage) and carry
the signed session token of each search; the server side is in
``webapp/search_history.py``.
"""

from __future__ import annotations

import time
from datetime import datetime

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback_context, html, no_update
from dash.exceptions import PreventUpdate

from webapp.callbacks.graph_utils import load_graph_cached
from webapp.search_history import (
    MAX_HISTORY,
    RERUN_FIELDS,
    delete_session,
    read_session_meta,
)
from webapp.utils import SessionPathError, cy_container_visibility, resolve_session_savepath

EDGE_LABELS = {"co-occurrence": "co-mention", "semantic": "semantic"}


def _entries(history):
    """Normalise the store: older versions kept plain query strings."""
    out = []
    for item in history or []:
        if isinstance(item, str):
            out.append({"query": item})
        elif isinstance(item, dict):
            out.append(item)
    return out


def _entry_from_meta(token, meta):
    return {
        "token": token,
        "query": meta.get("query"),
        "label": meta.get("label"),
        "kind": meta.get("kind", "search"),
        "created": meta.get("created"),
        "stats": meta.get("stats") or {},
        "edge_method": meta.get("edge_method"),
        "rerun": {k: meta.get(v) for k, v in RERUN_FIELDS.items() if meta.get(v) is not None}
        if meta.get("kind", "search") == "search"
        else None,
    }


def _when(created):
    if not created:
        return ""
    try:
        return datetime.fromisoformat(created).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(created)


def _clicked_index(values):
    """Index of the pattern-matching button that fired (ignores re-renders)."""
    trig = callback_context.triggered
    if not trig or not trig[0].get("value"):
        raise PreventUpdate
    tid = callback_context.triggered_id
    if not isinstance(tid, dict):
        raise PreventUpdate
    return tid.get("index")


def _find(history, index):
    entries = _entries(history)
    if not isinstance(index, int) or not 0 <= index < len(entries):
        raise PreventUpdate
    return entries, entries[index]


def callbacks(app):
    # 1) Record every finished search (pipeline writes history.json next to it).
    @app.callback(
        Output("search-history-store", "data"),
        Input("current-session-path", "data"),
        State("search-history-store", "data"),
        prevent_initial_call=True,
    )
    def record_search(token, history):
        if not isinstance(token, str):
            raise PreventUpdate
        entries = _entries(history)
        if any(e.get("token") == token for e in entries):
            raise PreventUpdate  # reopened from the history: keep its place
        meta, _ = read_session_meta(token)
        if not meta:
            raise PreventUpdate  # e.g. a preloaded graph
        entry = _entry_from_meta(token, meta)
        # The same query searched again replaces an old query-only entry.
        entries = [e for e in entries if e.get("token") or e.get("query") != entry.get("query")]
        return [entry, *entries][:MAX_HISTORY]

    # 2) The list.
    @app.callback(
        Output("search-history-panel", "children"),
        Output("search-history-count", "children"),
        Input("search-history-store", "data"),
        Input("current-session-path", "data"),
    )
    def render_history(history, current):
        entries = _entries(history)
        if not entries:
            return (
                html.Div(
                    "Finished searches appear here. You can reopen their networks, "
                    "run them again or delete them.",
                    className="search-history-empty",
                ),
                "",
            )
        items = []
        for i, e in enumerate(entries):
            token = e.get("token")
            available = bool(token) and read_session_meta(token)[1]
            is_current = bool(token) and token == current
            title = e.get("query") or e.get("label") or "(untitled)"
            stats = e.get("stats") or {}
            bits = [_when(e.get("created"))]
            if stats:
                bits.append(f"{stats.get('articles', 0)} articles · {stats.get('nodes', 0)} nodes")
            if e.get("edge_method"):
                bits.append(EDGE_LABELS.get(e["edge_method"], e["edge_method"]))
            if e.get("kind") in ("file", "graph_file"):
                bits.append(e.get("label") or "file")
            if token and not available:
                bits.append("results expired")
            can_rerun = bool(e.get("rerun")) or (not token and e.get("query"))
            items.append(
                html.Div(
                    [
                        html.Div(
                            [
                                html.Div(title, className="search-history-query", title=title),
                                html.Div(
                                    " · ".join(b for b in bits if b),
                                    className="search-history-meta",
                                ),
                            ],
                            className="search-history-text",
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    html.I(className="bi bi-eye"),
                                    id={"type": "history-open", "index": i},
                                    className="search-history-btn",
                                    title="Showing this network" if is_current else "View this network",
                                    disabled=not available or is_current,
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-repeat"),
                                    id={"type": "history-rerun", "index": i},
                                    className="search-history-btn",
                                    title="Run this search again with its settings",
                                    disabled=not can_rerun,
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-trash"),
                                    id={"type": "history-delete", "index": i},
                                    className="search-history-btn search-history-delete",
                                    title="The network on screen cannot be deleted"
                                    if is_current
                                    else "Delete this search and its saved results",
                                    disabled=is_current,
                                ),
                            ],
                            className="search-history-actions",
                        ),
                    ],
                    className="search-history-item" + (" is-current" if is_current else ""),
                )
            )
        return html.Div(items, className="search-history-list"), f"({len(entries)})"

    # 3) View: open the saved network (like a finished search, without re-running it).
    @app.callback(
        Output("cy-graph-container", "style", allow_duplicate=True),
        Output("is-new-graph", "data", allow_duplicate=True),
        Output("pmid-title-dict", "data", allow_duplicate=True),
        Output("pmid-citation-dict", "data", allow_duplicate=True),
        Output("current-session-path", "data", allow_duplicate=True),
        Output("total-stats", "data", allow_duplicate=True),
        Output("session-language", "data", allow_duplicate=True),
        Output("sidebar-panel-toggle", "active_tab", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Output("expand-node-history", "data", allow_duplicate=True),
        Output("data-input", "value", allow_duplicate=True),
        Input({"type": "history-open", "index": ALL}, "n_clicks"),
        State("search-history-store", "data"),
        prevent_initial_call=True,
    )
    def open_history(clicks, history):
        _, entry = _find(history, _clicked_index(clicks))
        token = entry.get("token")
        meta, available = read_session_meta(token) if token else (None, False)
        if not available:
            raise PreventUpdate
        try:
            G = load_graph_cached(resolve_session_savepath(token)["graph"])
        except (SessionPathError, OSError):
            raise PreventUpdate from None
        citations = {
            pmid: m.get("citation_count")
            for pmid, m in G.graph.get("pmid_metadata", {}).items()
            if isinstance(m, dict)
        }
        stats = {
            "articles": len(G.graph.get("pmid_title", {})),
            "nodes": G.number_of_nodes(),
            "edges": G.number_of_edges(),
        }
        return (
            cy_container_visibility.visible,
            True,
            G.graph.get("pmid_title", {}),
            citations,
            token,
            stats,
            (meta or {}).get("language") or "English",
            "graph",
            [],
            [],
            (meta or {}).get("query") or no_update,
        )

    # 4) Re-run: put the settings back in the form, then (client side) the query,
    # then submit. Writing input-type-selection rebuilds the query textarea
    # (input_type_update.py) and empties it, so the query is filled in afterwards
    # and the input type is only written when it differs.
    @app.callback(
        *[Output(cid, "value", allow_duplicate=True) for cid in RERUN_FIELDS],
        Output("search-history-rerun", "data"),
        Input({"type": "history-rerun", "index": ALL}, "n_clicks"),
        State("search-history-store", "data"),
        State("input-type-selection", "value"),
        prevent_initial_call=True,
    )
    def rerun_history(clicks, history, current_input_type):
        _, entry = _find(history, _clicked_index(clicks))
        query = entry.get("query")
        if not query:
            raise PreventUpdate
        settings = dict(entry.get("rerun") or {"api-toggle-items": "api"})
        if settings.get("input-type-selection", current_input_type) == current_input_type:
            settings.pop("input-type-selection", None)
        values = [settings.get(cid, no_update) for cid in RERUN_FIELDS]
        return (*values, {"nonce": time.time(), "query": query})

    app.clientside_callback(
        """
        function(req) {
            const dc = window.dash_clientside;
            if (!req || !req.nonce || !req.query) return dc.no_update;
            // Wait for a rebuilt query box, fill it, then submit.
            setTimeout(function () {
                dc.set_props("data-input", { value: req.query });
                setTimeout(function () {
                    const box = document.getElementById("data-input");
                    const btn = document.getElementById("submit-button");
                    if (box && box.value === req.query && btn && !btn.disabled) btn.click();
                }, 300);
            }, 400);
            return dc.no_update;
        }
        """,
        Output("search-history-rerun", "data", allow_duplicate=True),
        Input("search-history-rerun", "data"),
        prevent_initial_call=True,
    )

    # 5) Delete: confirm, then remove the entry and its saved results.
    @app.callback(
        Output("search-history-delete-confirm", "displayed"),
        Output("search-history-delete-confirm", "message"),
        Output("search-history-delete-pending", "data"),
        Input({"type": "history-delete", "index": ALL}, "n_clicks"),
        State("search-history-store", "data"),
        prevent_initial_call=True,
    )
    def ask_delete(clicks, history):
        index = _clicked_index(clicks)
        _, entry = _find(history, index)
        title = entry.get("query") or entry.get("label") or "this search"
        what = "and its saved network" if entry.get("token") else "from the history"
        return True, f'Delete "{title[:80]}" {what}?', {"index": index, "token": entry.get("token")}

    @app.callback(
        Output("search-history-store", "data", allow_duplicate=True),
        Input("search-history-delete-confirm", "submit_n_clicks"),
        State("search-history-delete-pending", "data"),
        State("search-history-store", "data"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def confirm_delete(_n, pending, history, current):
        if not pending:
            raise PreventUpdate
        entries = _entries(history)
        index, token = pending.get("index"), pending.get("token")
        if not isinstance(index, int) or not 0 <= index < len(entries):
            raise PreventUpdate
        if entries[index].get("token") != token:
            raise PreventUpdate  # the list changed in between
        if token and token != current:
            delete_session(token)
        return entries[:index] + entries[index + 1 :]
