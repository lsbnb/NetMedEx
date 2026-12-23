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

from netmedex.graph import save_graph
from netmedex.graph_merge import merge_graphs, preview_join_stats, synthesize_joined_query
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.chat_language import infer_display_language
from webapp.research_report import records
from webapp.search_history import (
    MAX_HISTORY,
    RERUN_FIELDS,
    delete_session,
    read_session_meta,
    write_session_meta,
)
from webapp.utils import (
    SessionPathError,
    cy_container_visibility,
    generate_session_id,
    get_data_savepath,
    make_session_token,
    resolve_session_savepath,
)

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
        "round_number": meta.get("round_number"),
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


def _can_rerun_entry(entry: dict) -> bool:
    """Return True when a history item has stored settings or an original question to re-run."""
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("rerun")) or bool(str(entry.get("query") or "").strip())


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
    app.clientside_callback(
        """
        function(request, token, cancel, reset, rerun, source, mode) {
            // Dash batches mode switches with the request. Inspect every trigger.
            const requested = window.dash_clientside.callback_context.triggered.some(
                t => t.prop_id === "supplement-request.data"
            );
            if (!requested || !request || !token || source !== "api" || mode !== "query")
                return [null, true, ""];
            return [{parent:token, positions:request.positions,
                     origin:request.origin, suggestion:request.question}, false,
                "Supplement · Submit to integrate with this network and keep the original."];
        }
        """,
        Output("supplement-pending","data"),
        Output("supplement-banner","hidden"),
        Output("supplement-caption","children"),
        Input("supplement-request","data"),
        Input("current-session-path","data"),
        Input("cancel-supplement","n_clicks"),
        Input("reset-button","n_clicks"),
        Input("search-history-rerun","data"),
        Input("api-toggle-items","value"),
        Input("input-type-selection","value"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("supplement-report","children"),
        Output("supplement-panel","hidden"),
        Output("supplement-only", "value"),
        Output("supplement-only", "label"),
        Output("supplement-only", "disabled"),
        Input("current-session-path", "data"),
    )
    def render_supplement(token):
        from webapp.supplement import report_view
        card, label, disabled = report_view(token)
        return card, card is None, False, label, disabled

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
        related = []
        child = meta.get("supplement_token")
        if child and not any(e.get("token") == child for e in entries):
            raw, available = read_session_meta(child)
            if raw and available:
                related.append(_entry_from_meta(child, raw))
        return [entry, *related, *entries][:MAX_HISTORY]

    # 2) The list.
    @app.callback(
        Output("search-history-panel", "children"),
        Output("search-history-count", "children"),
        Input("search-history-store", "data"),
        Input("current-session-path", "data"),
        Input("history-clear-selection-btn", "n_clicks"),
        Input("nexia-history-refresh", "data"),
        Input("chat-scope-state", "data"),
        State("search-history-selected-tokens", "data"),
    )
    def render_history(history, current, _clear_clicks=None, _refresh=None, _scope=None, selected_tokens=None):
        entries = _entries(history)
        if not entries:
            return (
                html.Div(
                    "Finished searches appear here. You can reopen their networks, "
                    "join multiple searches, run them again or delete them.",
                    className="search-history-empty",
                ),
                "",
            )
        triggered = [t["prop_id"] for t in callback_context.triggered] if callback_context else []
        if "history-clear-selection-btn.n_clicks" in triggered:
            selected_set = set()
        else:
            selected_set = {str(t) for t in (selected_tokens or []) if t}
        items = []
        for i, e in enumerate(entries):
            token = e.get("token")
            available = bool(token) and read_session_meta(token)[1]
            is_current = bool(token) and token == current
            is_joined = e.get("kind") == "joined"
            title = e.get("query") or e.get("label") or "(untitled)"
            stats = e.get("stats") or {}
            bits = [_when(e.get("created"))]
            if available:
                count = len(records(resolve_session_savepath(token)["graph"]))
                if count:
                    bits.append("1 message" if count == 1 else f"{count} messages")
            if e.get("round_number"):
                bits.append(f"Round {e['round_number']}")
            if stats:
                bits.append(f"{stats.get('articles', 0)} articles · {stats.get('nodes', 0)} nodes")
            if e.get("edge_method"):
                bits.append(EDGE_LABELS.get(e["edge_method"], e["edge_method"]))
            if e.get("kind") in ("file", "graph_file"):
                bits.append(e.get("label") or "file")
            if token and not available:
                bits.append("results expired")
            meta_children: list = [" · ".join(b for b in bits if b)]
            if e.get("kind") in ("integrated", "supplement"):
                badge = "Integrated" if e["kind"] == "integrated" else "Supplement"
                meta_children.append(html.Span(badge, className="search-history-joined-badge"))
                if e["kind"] == "integrated":
                    title = e.get("label") or title
                    if e.get("round_number"):
                        title = f"#{e['round_number']} · {title}"
            if is_joined:
                meta_children.append(html.Span("joined", className="search-history-joined-badge"))
            can_rerun = _can_rerun_entry(e)
            rerun_title = (
                "Run this search again with its settings"
                if e.get("rerun")
                else (
                    "Re-run this question as a new PubTator search"
                    if can_rerun
                    else "No original question recorded for this entry"
                )
            )
            items.append(
                html.Div(
                    [
                        dbc.Checkbox(
                            id={"type": "history-select", "index": i},
                            value=bool(token) and available and str(token) in selected_set,
                            disabled=not available,
                            className="search-history-check",
                        ),
                        html.Div(
                            [
                                html.Div(title, className="search-history-query", title=title),
                                html.Div(meta_children, className="search-history-meta"),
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
                                    title=rerun_title,
                                    disabled=not can_rerun,
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-download"),
                                    id={"type": "history-report", "index": i},
                                    className="search-history-btn",
                                    title="Download conversation and interactive network",
                                    disabled=not available,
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
        Input("history-bulk-view-btn", "n_clicks"),
        Input({"type":"round-open","index":ALL},"n_clicks"),
        State("current-session-path","data"),
        State("search-history-store", "data"),
        State("search-history-selected-tokens", "data"),
        prevent_initial_call=True,
    )
    def open_history(clicks, bulk_clicks, round_clicks, current, history, selected_tokens):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        if isinstance(callback_context.triggered_id, dict) and callback_context.triggered_id.get("type") == "round-open":
            field = _clicked_index(round_clicks)
            meta, _ = read_session_meta(current)
            if not meta or field not in ("parent_token", "supplement_token"):
                raise PreventUpdate
            target = meta.get(field)
            previous, available = read_session_meta(target)
            if not available:
                raise PreventUpdate
            entry = _entry_from_meta(target, previous or {})
        elif trig == "history-bulk-view-btn":
            if not bulk_clicks or not selected_tokens or len(selected_tokens) != 1:
                raise PreventUpdate
            tok = selected_tokens[0]
            entry = next((e for e in _entries(history) if e.get("token") == tok), None)
            if not entry:
                raise PreventUpdate
        else:
            _, entry = _find(history, _clicked_index(clicks))
        token = entry.get("token")
        meta, available = read_session_meta(token) if token else (None, False)
        if not available:
            raise PreventUpdate
        try:
            G = load_graph_cached(resolve_session_savepath(token)["graph"])
        except (SessionPathError, OSError):
            raise PreventUpdate from None
        from webapp.callbacks.graph_update import build_pmid_citation_dict

        citations = build_pmid_citation_dict(G)
        stats = {
            "articles": len(G.graph.get("pmid_title", {})),
            "nodes": G.number_of_nodes(),
            "edges": G.number_of_edges(),
        }
        open_q = str((meta or {}).get("query") or G.graph.get("query") or "").strip()
        q_lang = infer_display_language(open_q) if open_q else ""
        restored_lang = (
            q_lang
            if (q_lang and q_lang != "English")
            else ((meta or {}).get("language") or G.graph.get("language") or "English")
        )
        return (
            cy_container_visibility.visible,
            True,
            G.graph.get("pmid_title", {}),
            citations,
            token,
            stats,
            restored_lang,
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
        Input("history-bulk-rerun-btn", "n_clicks"),
        State("search-history-store", "data"),
        State("input-type-selection", "value"),
        State("search-history-selected-tokens", "data"),
        prevent_initial_call=True,
    )
    def rerun_history(clicks, bulk_clicks, history, current_input_type, selected_tokens):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        if trig == "history-bulk-rerun-btn":
            if not bulk_clicks or not selected_tokens or len(selected_tokens) != 1:
                raise PreventUpdate
            tok = selected_tokens[0]
            entry = next((e for e in _entries(history) if e.get("token") == tok), None)
            if not entry:
                raise PreventUpdate
        else:
            _, entry = _find(history, _clicked_index(clicks))
        query = str(entry.get("query") or "").strip()
        if not query:
            raise PreventUpdate
        settings = dict(entry.get("rerun") or {"api-toggle-items": "api", "input-type-selection": "query"})
        if not entry.get("rerun") and entry.get("edge_method") in ("semantic", "co-occurrence"):
            settings["edge-method"] = entry["edge_method"]
        if settings.get("input-type-selection", current_input_type) == current_input_type:
            settings.pop("input-type-selection", None)
        values = [settings.get(cid, no_update) for cid in RERUN_FIELDS]
        return (*values, {"nonce": time.time(), "query": query})

    app.clientside_callback(
        """
        function(req) {
            const dc = window.dash_clientside;
            if (!req || !req.nonce || !req.query) return dc.no_update;
            // Wait for any api/graph_file -> query UI rebuild, fill data-input, then submit.
            let attempts = 0;
            function trySubmit() {
                attempts += 1;
                const box = document.getElementById("data-input");
                if (box) {
                    if (box.value !== req.query) {
                        dc.set_props("data-input", { value: req.query });
                    }
                    const btn = document.getElementById("submit-button");
                    if (box.value === req.query && btn && !btn.disabled) {
                        btn.click();
                        return;
                    }
                }
                if (attempts < 10) {
                    setTimeout(trySubmit, 150);
                }
            }
            setTimeout(trySubmit, 350);
            return dc.no_update;
        }
        """,
        Output("search-history-rerun", "data", allow_duplicate=True),
        Input("search-history-rerun", "data"),
        prevent_initial_call=True,
    )

    # 5) Delete: confirm, then remove the entry (or bulk-selected entries) and saved results.
    @app.callback(
        Output("search-history-delete-confirm", "displayed"),
        Output("search-history-delete-confirm", "message"),
        Output("search-history-delete-pending", "data"),
        Input({"type": "history-delete", "index": ALL}, "n_clicks"),
        Input("history-bulk-delete-btn", "n_clicks"),
        State("search-history-store", "data"),
        State("search-history-selected-tokens", "data"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def ask_delete(clicks, bulk_clicks, history, selected_tokens, current):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        if trig == "history-bulk-delete-btn":
            if not bulk_clicks or not selected_tokens:
                raise PreventUpdate
            deletable = [t for t in selected_tokens if t and t != current]
            if not deletable:
                raise PreventUpdate
            skipped_note = (
                " (the network currently on screen will be kept)"
                if len(deletable) < len(selected_tokens)
                else ""
            )
            return (
                True,
                f"Delete {len(deletable)} selected search(es) and their saved networks{skipped_note}?",
                {"bulk_tokens": deletable},
            )
        index = _clicked_index(clicks)
        _, entry = _find(history, index)
        title = entry.get("query") or entry.get("label") or "this search"
        what = "and its saved network" if entry.get("token") else "from the history"
        return True, f'Delete "{title[:80]}" {what}?', {"index": index, "token": entry.get("token")}

    @app.callback(
        Output("search-history-store", "data", allow_duplicate=True),
        Output("search-history-selected-tokens", "data", allow_duplicate=True),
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
        bulk_tokens = pending.get("bulk_tokens")
        if isinstance(bulk_tokens, list) and bulk_tokens:
            drop_set = {t for t in bulk_tokens if t and t != current}
            for tok in drop_set:
                delete_session(tok)
            remaining = [e for e in entries if e.get("token") not in drop_set]
            return remaining, []
        index, token = pending.get("index"), pending.get("token")
        if not isinstance(index, int) or not 0 <= index < len(entries):
            raise PreventUpdate
        if entries[index].get("token") != token:
            raise PreventUpdate  # the list changed in between
        if token and token != current:
            delete_session(token)
        return entries[:index] + entries[index + 1 :], no_update

    # 6) Join & bulk actions for multiple saved networks from Search History.
    @app.callback(
        Output("search-history-selected-tokens", "data"),
        Output("search-history-join-bar", "style"),
        Output("history-open-join-modal-btn", "disabled"),
        Output("history-join-btn-label", "children"),
        Output("history-bulk-view-btn", "disabled"),
        Output("history-bulk-rerun-btn", "disabled"),
        Output("history-bulk-delete-btn", "disabled"),
        Input({"type": "history-select", "index": ALL}, "value"),
        Input("history-clear-selection-btn", "n_clicks"),
        State("search-history-store", "data"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def sync_history_selection(values, _clear_clicks, history, current):
        trig = [t["prop_id"] for t in callback_context.triggered]
        if "history-clear-selection-btn.n_clicks" in trig:
            return [], {"display": "none"}, True, "Join Selected", True, True, True

        entries = _entries(history)
        selected: list[str] = []
        selected_entries: list[dict] = []
        seen: set[str] = set()
        for idx, checked in enumerate(values or []):
            if checked and idx < len(entries):
                tok = entries[idx].get("token")
                if tok and tok not in seen:
                    seen.add(tok)
                    selected.append(tok)
                    selected_entries.append(entries[idx])

        if not selected:
            return [], {"display": "none"}, True, "Join Selected", True, True, True
        label = (
            f"Join Selected ({len(selected)})"
            if len(selected) >= 2
            else "Select 2+ to join"
        )
        can_view = (
            len(selected) == 1
            and selected[0] != current
            and bool(read_session_meta(selected[0])[1])
        )
        can_rerun = len(selected_entries) == 1 and _can_rerun_entry(selected_entries[0])
        can_delete = any(tok != current for tok in selected)
        return (
            selected,
            {"display": "flex"},
            len(selected) < 2,
            label,
            not can_view,
            not can_rerun,
            not can_delete,
        )

    @app.callback(
        Output("join-history-modal", "is_open", allow_duplicate=True),
        Output("join-history-preview-summary", "children"),
        Output("join-history-query-input", "value"),
        Output("join-history-llm-note", "children"),
        Output("join-history-status", "children", allow_duplicate=True),
        Input("history-open-join-modal-btn", "n_clicks"),
        Input("join-history-suggest-btn", "n_clicks"),
        Input("join-history-cancel-btn", "n_clicks"),
        State("search-history-selected-tokens", "data"),
        State("search-history-store", "data"),
        State("llm-provider-selector", "value"),
        State("openai-api-key-input", "value"),
        State("openai-model-selector", "value"),
        State("openai-custom-model-input", "value"),
        State("google-api-key-input", "value"),
        State("google-model-selector", "value"),
        State("google-safety-setting", "value"),
        State("llm-base-url-input", "value"),
        State("llm-model-input", "value"),
        State("openrouter-api-key-input", "value"),
        State("openrouter-model-selector", "value"),
        State("openrouter-custom-model-input", "value"),
        State("nvidia-api-key-input", "value"),
        State("nvidia-nim-base-url-input", "value"),
        State("nvidia-model-selector", "value"),
        State("groq-api-key-input", "value"),
        State("groq-model-selector", "value"),
        State("groq-custom-model-input", "value"),
        State("anthropic-api-key-input", "value"),
        State("anthropic-model-selector", "value"),
        State("anthropic-custom-model-input", "value"),
        prevent_initial_call=True,
    )
    def manage_join_modal(
        open_clicks,
        suggest_clicks,
        cancel_clicks,
        selected_tokens,
        history,
        llm_provider,
        openai_api_key,
        openai_model,
        openai_custom_model,
        google_api_key,
        google_model,
        google_safety_setting,
        llm_base_url,
        llm_model,
        openrouter_api_key,
        openrouter_model,
        openrouter_custom_model,
        nvidia_api_key,
        nvidia_nim_base_url,
        nvidia_model,
        groq_api_key,
        groq_model,
        groq_custom_model,
        anthropic_api_key,
        anthropic_model,
        anthropic_custom_model,
    ):
        trig = callback_context.triggered[0]["prop_id"].split(".")[0] if callback_context.triggered else ""
        if trig == "join-history-cancel-btn" and cancel_clicks:
            return False, no_update, no_update, no_update, ""
        if trig == "history-open-join-modal-btn" and not open_clicks:
            raise PreventUpdate
        if trig == "join-history-suggest-btn" and not suggest_clicks:
            raise PreventUpdate

        tokens = [t for t in (selected_tokens or []) if t]
        if len(tokens) < 2:
            raise PreventUpdate

        entry_by_tok = {e.get("token"): e for e in _entries(history) if e.get("token")}
        graphs = []
        queries = []
        preferred_lang = None
        for tok in tokens:
            try:
                sp = resolve_session_savepath(tok)
                G = load_graph_cached(sp["graph"])
            except (SessionPathError, OSError):
                continue
            graphs.append(G)
            ent = entry_by_tok.get(tok) or {}
            q = str(G.graph.get("question") or G.graph.get("query") or ent.get("query") or ent.get("label") or "").strip()
            if q:
                queries.append(q)
            if not preferred_lang and G.graph.get("language"):
                preferred_lang = G.graph.get("language")

        if len(graphs) < 2:
            return (
                True,
                html.Div("Need at least 2 saved networks on disk to join.", className="text-danger small"),
                "",
                "",
                "",
            )

        stats = preview_join_stats(graphs)
        llm_client = None
        try:
            from webapp.callbacks.chat_callbacks import _initialize_llm_from_callback_state

            llm_client = _initialize_llm_from_callback_state(
                llm_provider=llm_provider,
                openai_api_key=openai_api_key,
                openai_model=openai_model,
                openai_custom_model=openai_custom_model,
                google_api_key=google_api_key,
                google_model=google_model,
                google_safety_setting=google_safety_setting,
                llm_base_url=llm_base_url,
                llm_model=llm_model,
                openrouter_api_key=openrouter_api_key,
                openrouter_model=openrouter_model,
                openrouter_custom_model=openrouter_custom_model,
                nvidia_api_key=nvidia_api_key,
                nvidia_nim_base_url=nvidia_nim_base_url,
                nvidia_model=nvidia_model,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                groq_custom_model=groq_custom_model,
                anthropic_api_key=anthropic_api_key,
                anthropic_model=anthropic_model,
                anthropic_custom_model=anthropic_custom_model,
            )
        except Exception:
            llm_client = None

        suggested_query, used_llm = synthesize_joined_query(
            queries,
            llm_client=llm_client,
            preferred_language=preferred_lang,
        )

        shared_text = ", ".join(stats["top_shared_names"]) if stats["top_shared_names"] else "none yet"
        preview_ui = html.Div(
            [
                html.Div(
                    [
                        html.Strong(f"Merging {len(graphs)} saved networks"),
                        html.Span(
                            f" · {stats['articles']} unique articles (PMID-deduplicated)"
                            f" · ~{stats['union_nodes']} union concepts"
                            f" · {stats['shared_nodes']} shared across searches",
                        ),
                    ]
                ),
                html.Div(
                    [html.Span("Top shared core entities: ", className="fw-semibold"), html.Span(shared_text)],
                    className="mt-1 text-muted",
                ),
            ]
        )
        note = (
            "Drafted by LLM from your selected queries — edit freely before creating."
            if used_llm
            else "Combined from selected queries (LLM unavailable) — edit to refine the research focus."
        )
        return True, preview_ui, suggested_query, note, ""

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
        Output("join-history-modal", "is_open", allow_duplicate=True),
        Output("search-history-selected-tokens", "data", allow_duplicate=True),
        Output("join-history-status", "children", allow_duplicate=True),
        Input("join-history-confirm-btn", "n_clicks"),
        State("search-history-selected-tokens", "data"),
        State("search-history-store", "data"),
        State("join-history-query-input", "value"),
        State("join-history-mode", "value"),
        prevent_initial_call=True,
    )
    def confirm_join_networks(n_clicks, selected_tokens, history, custom_query, mode):
        if not n_clicks:
            raise PreventUpdate

        tokens = [t for t in (selected_tokens or []) if t]
        if len(tokens) < 2:
            raise PreventUpdate

        entry_by_tok = {e.get("token"): e for e in _entries(history) if e.get("token")}
        graphs = []
        labels = []
        source_queries = []
        preferred_lang = None
        for tok in tokens:
            try:
                sp = resolve_session_savepath(tok)
                G = load_graph_cached(sp["graph"])
            except (SessionPathError, OSError):
                continue
            graphs.append(G)
            ent = entry_by_tok.get(tok) or {}
            q = str(G.graph.get("question") or G.graph.get("query") or ent.get("query") or ent.get("label") or "").strip()
            labels.append(ent.get("label") or q)
            if q:
                source_queries.append(q)
            if not preferred_lang and G.graph.get("language"):
                preferred_lang = G.graph.get("language")

        if len(graphs) < 2:
            err = dbc.Alert("Could not load at least 2 saved networks.", color="danger", className="py-1 px-2 small mb-0")
            return (*([no_update] * 13), err)

        final_query = " ".join(str(custom_query or "").split()).strip()
        if not final_query:
            final_query, _ = synthesize_joined_query(source_queries, preferred_language=preferred_lang)

        try:
            from webapp.callbacks.graph_update import build_pmid_citation_dict
            from webapp.chat_language import infer_display_language

            lang = infer_display_language(final_query) if any(ord(c) > 127 for c in final_query) else (preferred_lang or "English")
            G_merged, stats = merge_graphs(
                graphs,
                joined_query=final_query,
                source_labels=labels,
                language=lang,
                mode=mode or "union",
            )
            sid = generate_session_id()
            new_savepath = get_data_savepath(sid, create=True)
            save_graph(G_merged, new_savepath["graph"], "pickle")
            new_token = make_session_token(sid)
            write_session_meta(
                new_savepath,
                query=final_query,
                label=final_query[:60],
                kind="joined",
                language=lang,
                edge_method=G_merged.graph.get("edge_method"),
                weighting_method=G_merged.graph.get("weighting_method"),
                stats=stats,
                joined_from=source_queries,
            )
            citations = build_pmid_citation_dict(G_merged)
        except Exception as exc:
            err = dbc.Alert(f"Join failed: {exc}", color="danger", className="py-1 px-2 small mb-0")
            return (*([no_update] * 13), err)

        return (
            cy_container_visibility.visible,
            True,
            G_merged.graph.get("pmid_title", {}),
            citations,
            new_token,
            {
                "articles": stats["articles"],
                "nodes": stats["nodes"],
                "edges": stats["edges"],
            },
            lang,
            "graph",
            [],
            [],
            final_query,
            False,
            [],
            "",
        )
