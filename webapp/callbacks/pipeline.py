from __future__ import annotations

import logging
import os
import threading
import time
from queue import Queue

import dash_bootstrap_components as dbc
import networkx as nx
from dash import Input, Output, State, html, no_update

from netmedex.cli_utils import load_pmids
from netmedex.exceptions import (
    EmptyInput,
    NoArticles,
    RetryableError,
    UnsuccessfulRequest,
)
from netmedex.graph import PubTatorGraphBuilder, safe_load_graph_pickle, save_graph
from netmedex.headers import (
    PUBTATOR_QUERY_HEADER,
    QUERY_HEADER,
    parse_kv_headers,
    read_file_headers,
)
from netmedex.normalization import normalize_knowledge_graph
from netmedex.provenance import record_provenance, top_entity_names
from netmedex.pubtator import PubTatorAPI
from netmedex.pubtator_parser import PubTatorIO
from netmedex.utils_threading import run_thread_with_error_notification
from webapp.llm import (
    LLMClient,
    contains_cjk,
    initialize_llm_client_from_settings,
    keywordize_search_query,
    llm_client,
    strip_cjk_glosses,
)
from webapp.search_history import write_session_meta
from webapp.upload_limits import (
    MAX_GRAPH_UPLOAD_BYTES,
    MAX_PMID_UPLOAD_BYTES,
    MAX_PUBTATOR_UPLOAD_BYTES,
    decode_upload_bytes,
    decode_upload_text,
)
from webapp.utils import (
    cy_container_visibility,
    display,
    generate_session_id,
    get_data_savepath,
    make_session_token,
)

logger = logging.getLogger(__name__)


def _allow_query_relaxation(hit_count: int, *, supplement: bool) -> bool:
    # Relaxing drops a trailing AND clause, often the exact entity under review.
    # Keep even a single targeted hit. Preserve the existing no-hit fallback.
    return hit_count == 0 or (not supplement and hit_count < 5)


def _ai_progress_label(text: str):
    """Build a progress status label prefixed with a monochrome AI icon."""
    return [
        html.I(
            className="bi bi-stars me-1",
            style={"color": "var(--nm-teal, #0f5e59)"},
        ),
        text,
    ]


def detect_query_language(text: str) -> str:
    """
    Detect the primary language of a query string using Unicode character ranges.
    Returns a human-readable language name suitable for use in LLM prompts.
    """
    if not text:
        return "English"
    # Japanese: Hiragana (U+3040-U+309F) or Katakana (U+30A0-U+30FF)
    if any("\u3040" <= c <= "\u309f" or "\u30a0" <= c <= "\u30ff" for c in text):
        return "Japanese"
    # Korean: Hangul (U+AC00-U+D7AF)
    if any("\uac00" <= c <= "\ud7af" for c in text):
        return "Korean"
    # CJK Unified Ideographs — Chinese (after Japanese check, so this catches Chinese)
    if any("\u4e00" <= c <= "\u9fff" for c in text):
        return "Traditional Chinese"
    return "English"


def callbacks(app):
    @app.callback(
        Output("cy-graph-container", "style", allow_duplicate=True),
        Output("memory-graph-cut-weight", "data", allow_duplicate=True),
        Output("is-new-graph", "data"),
        Output("pmid-title-dict", "data"),
        Output("pmid-citation-dict", "data"),
        Output("current-session-path", "data"),
        Output("total-stats", "data"),
        Output("session-language", "data"),
        Output("sidebar-panel-toggle", "active_tab", allow_duplicate=True),
        Output("output", "children", allow_duplicate=True),
        Output("data-input", "value", allow_duplicate=True),
        Output("input-type-selection", "value", allow_duplicate=True),
        Output("twohop-highlight-paths", "data", allow_duplicate=True),
        Input("submit-button", "n_clicks"),
        [
            State("api-toggle-items", "value"),
            State("sort-toggle-methods", "value"),
            State("input-type-selection", "value"),
            State("data-input", "value"),
            State("pmid-file-data", "contents"),
            State("pubtator-file-data", "contents"),
            State("pubtator-file-data", "filename"),
            State("graph-file-data", "contents"),
            State("graph-cut-weight", "value"),
            State("max-edges", "value"),
            State("max-articles", "value"),
            State("pubtator-params", "value"),
            State("cy-params", "value"),
            State("weighting-method", "value"),
            State("node-type", "value"),
            State("ai-search-toggle", "value"),
            State("mechanism-focus-toggle", "value"),
            State("edge-method", "value"),
            State("semantic-threshold", "value"),
            # LLM Configuration States (to handle background process isolation)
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
            State("normalization-toggle", "value"),
            State("relation-verification-toggle", "value"),
            State("relation-verifier-provider", "value"),
            State("relation-verifier-api-key", "value"),
            State("relation-verifier-model", "value"),
            State("relation-verifier-custom-model", "value"),
            State("relation-verifier-base-url", "value"),
            State("network-profile-selector", "value"),
            State("supplement-pending", "data"),
            State("current-session-path", "data"),
        ],
        running=[
            (Output("submit-button", "disabled"), True, False),
            (Output("progress-card", "style"), display.block, display.none),
            # Shown at once on Submit: the background job needs a few seconds to
            # start, and the card used to sit at an empty 0% (or the previous
            # run's last message) until its first progress report.
            (Output("progress", "value"), 0, 0),
            (Output("progress", "label"), "", ""),
            (Output("progress-status", "children"), "Starting…", ""),
        ],
        progress=[
            Output("progress", "value"),
            Output("progress", "max"),
            Output("progress", "label"),
            Output("progress-status", "children"),
        ],
        prevent_initial_call=True,
        background=True,
        cancel=[Input("reset-button", "n_clicks")],
    )
    def run_pubtator3_api(
        set_progress,
        btn,
        source,
        sort_by,
        input_type,
        data_input,
        pmid_file_data,
        pubtator_file_data,
        pubtator_filename,
        graph_file_data,
        weight,
        max_edges,
        max_articles,
        pubtator_params,
        cy_params,
        weighting_method,
        node_type,
        ai_search_toggle,
        mechanism_focus_toggle,
        edge_method,
        semantic_threshold,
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
        normalization_toggle,
        relation_verification_toggle,
        relation_verifier_provider,
        relation_verifier_api_key,
        relation_verifier_model,
        relation_verifier_custom_model,
        relation_verifier_base_url,
        network_profile_value,
        pending=None,
        current_token=None,
    ):
        try:
            # Compact the diskcache WAL before starting so accumulated writes
            # from previous runs don't block set_progress() calls mid-callback.
            try:
                import sqlite3 as _sqlite3
                from pathlib import Path as _Path

                _wal_db = _Path(__file__).parent.parent / "cache" / "cache.db"
                if _wal_db.exists():
                    _wconn = _sqlite3.connect(str(_wal_db))
                    _wconn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    _wconn.close()
                    logger.debug("WAL checkpoint completed before run_pubtator3_api")
            except Exception:
                pass

            if network_profile_value:
                os.environ["NETMEDEX_NETWORK_PROFILE"] = str(network_profile_value).strip()
            # Initialize progress bar to empty/start
            set_progress((0, 100, "0%", "Initializing..."))
            # ----------------------------------------------------------------
            # GRAPH FILE BYPASS: restore session from uploaded .pkl file
            # ----------------------------------------------------------------
            from webapp.supplement import finish, validate_parent

            parent_path = validate_parent(pending, current_token, source, input_type)
            session_id = generate_session_id()
            savepath = get_data_savepath(session_id)
            session_token = make_session_token(session_id)

            # Auto-detect if a Graph (.pkl) file was uploaded under "PubTator File" mode
            if source == "file" and pubtator_file_data:
                try:
                    is_pkl_name = str(pubtator_filename or "").lower().endswith(".pkl")
                    _, raw_probe = decode_upload_bytes(
                        pubtator_file_data,
                        max_bytes=MAX_GRAPH_UPLOAD_BYTES,
                        label="Uploaded file",
                    )
                    if is_pkl_name or raw_probe[:1] == b"\x80":
                        logger.info(
                            "Auto-detected Graph (.pkl) upload in PubTator File slot; routing to graph_file restore."
                        )
                        source = "graph_file"
                        graph_file_data = pubtator_file_data
                except Exception:
                    pass

            if source == "graph_file":
                if not graph_file_data:
                    raise EmptyInput("No Graph file uploaded")
                if os.getenv("ALLOW_UNSAFE_GRAPH_PICKLE_UPLOAD", "false").lower() not in {
                    "1",
                    "true",
                    "yes",
                }:
                    raise ValueError(
                        "Graph pickle upload is disabled by default for security. "
                        "Set ALLOW_UNSAFE_GRAPH_PICKLE_UPLOAD=true only for trusted files."
                    )

                # Decoding/validating/saving a session graph is a sub-second
                # operation, too fast for the progress bar's poll interval to
                # visibly animate through each step. A tiny pacing delay after
                # each real step gives the UI time to render and transition
                # smoothly instead of jumping straight from 0% to done.
                set_progress((1, 4, "25%", "Decoding uploaded file..."))
                _, graph_bytes = decode_upload_bytes(
                    graph_file_data,
                    max_bytes=MAX_GRAPH_UPLOAD_BYTES,
                    label="Graph pickle",
                )
                time.sleep(0.15)

                set_progress((2, 4, "50%", "Validating and loading graph..."))
                # Load and validate before writing to the trusted session path.
                G = safe_load_graph_pickle(graph_bytes)

                if not isinstance(G, nx.Graph):
                    raise ValueError(
                        "Invalid Graph file: not a NetworkX Graph object. "
                        "Please upload a file exported from NetMedEx Graph Panel."
                    )
                required_keys = ["pmid_title"]
                for k in required_keys:
                    if k not in G.graph:
                        raise ValueError(
                            f"Invalid Graph file: missing required metadata '{k}'. "
                            "Please upload a file exported from NetMedEx Graph Panel."
                        )
                time.sleep(0.15)

                set_progress((3, 4, "75%", "Saving session..."))
                with open(savepath["graph"], "wb") as f:
                    f.write(graph_bytes)
                time.sleep(0.15)

                num_articles = len(G.graph.get("pmid_title", {}))
                num_nodes = G.number_of_nodes()
                num_edges = G.number_of_edges()
                from webapp.callbacks.graph_update import build_pmid_citation_dict

                pmid_citation_dict = build_pmid_citation_dict(G)
                set_progress((4, 4, "100%", "Graph restored from file!"))
                write_session_meta(
                    savepath,
                    kind="graph_file",
                    query=str(G.graph.get("query") or "").strip() or None,
                    label=pubtator_filename or "Graph file (.pkl)",
                    edge_method=G.graph.get("edge_method"),
                    language=(G.graph.get("build_provenance") or {}).get("language"),
                    stats={"articles": num_articles, "nodes": num_nodes, "edges": num_edges},
                )
                logger.info(
                    f"Graph file loaded: {num_articles} articles, "
                    f"{num_nodes} nodes, {num_edges} edges"
                )
                return (
                    cy_container_visibility.visible,
                    weight,
                    True,
                    G.graph["pmid_title"],
                    pmid_citation_dict,
                    session_token,
                    {"articles": num_articles, "nodes": num_nodes, "edges": num_edges},
                    "English",  # Default language; user can switch in Chat
                    "graph",  # Switch to Graph tab
                    "",  # Clear any previous error
                    G.graph.get("query", ""),
                    G.graph.get("input_type", "query"),
                    [],  # clear twohop highlights from previous session
                )
            # ----------------------------------------------------------------

            initialize_llm_client_from_settings(
                llm_client,
                provider=llm_provider,
                openai_api_key=openai_api_key,
                openai_model=openai_model,
                openai_custom_model=openai_custom_model,
                google_api_key=google_api_key,
                google_model=google_model,
                google_safety_setting=google_safety_setting,
                local_base_url=llm_base_url,
                local_model=llm_model,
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
            logger.info(
                f"LLM Client initialized in background process: provider={llm_provider}, model={llm_client.model}"
            )

            # Check LLM configuration for semantic analysis *before* the PubTator
            # fetch below (which can take tens of seconds) instead of after --
            # this used to run right before graph construction, so a missing key
            # was only discovered once the whole literature search had already
            # completed and been thrown away.
            if edge_method == "semantic":
                if not llm_client.client and not llm_client.anthropic_client:
                    set_progress(
                        (
                            1,
                            1,
                            "",
                            "Error: Semantic analysis requires LLM configuration. Please set your API key in Advanced Settings.",
                        )
                    )
                    return (
                        no_update,
                        weight,
                        False,
                        no_update,
                        no_update,
                        no_update,
                        {"articles": 0, "nodes": 0, "edges": 0},
                        no_update,  # session-language
                        no_update,  # tab
                        html.Div(
                            dbc.Alert(
                                "Error: Semantic analysis requires LLM configuration. Please set your API key in Advanced Settings.",
                                color="danger",
                                dismissable=True,
                            ),
                            className="mt-3",
                        ),
                        no_update,
                        no_update,
                        no_update,  # twohop-highlight-paths
                    )

            _exception_msg = None
            _exception_type = None

            def custom_hook(args):
                nonlocal _exception_msg
                nonlocal _exception_type
                _exception_msg = args.exc_value
                _exception_type = args.exc_type

            use_mesh = "use_mesh" in pubtator_params
            full_text = "full_text" in pubtator_params
            fetch_citations = "fetch_citations" in pubtator_params
            community = "community" in cy_params

            def decode_file_content(contents, max_bytes, label):
                return decode_upload_text(contents, max_bytes=max_bytes, label=label)

            # Detect language from the raw user query (before AI translation)
            detected_language = (
                detect_query_language(data_input)
                if input_type == "query" and data_input
                else "English"
            )
            logger.info(f"Detected query language: {detected_language}")

            # Recorded in the graph's build provenance (netmedex/provenance.py).
            pubtator_query = None
            input_pmid_count = None
            requested_query = None

            if source == "api":
                query = None
                pmid_list = None
                # ... (existing api logic mostly unchanged, but we need to update the pmid_file decoding too)
                if input_type == "query":
                    query = data_input
                    detected_lang = detect_query_language(query)
                    if (
                        detected_lang != "English"
                        and not llm_client.client
                        and not llm_client.anthropic_client
                    ):
                        raise ValueError(
                            f"{detected_lang} Search requires an active LLM configuration "
                            "so NetMedEx can translate the query to PubTator-compatible English."
                        )

                    if ai_search_toggle:
                        if not llm_client.client and not llm_client.anthropic_client:
                            set_progress(
                                (
                                    0,
                                    1,
                                    "",
                                    "⚠️ AI Search skipped: LLM not configured. Using original query.",
                                )
                            )
                        else:
                            set_progress((0, 1, "", "(Step 0/2) AI Translating query..."))
                            try:
                                # For non-English queries, translate to English first so that
                                # translate_query_to_boolean() always receives English input.
                                # This prevents the boolean fallback from returning the original
                                # non-English text (which PubTator3 cannot search).
                                if detected_lang != "English":
                                    set_progress(
                                        (
                                            0,
                                            1,
                                            "",
                                            f"(Step 0a/2) Translating {detected_lang} query to English...",
                                        )
                                    )
                                    eng_query = (llm_client.translate_to_english(query) or "").strip()
                                    if not eng_query or contains_cjk(eng_query):
                                        # Empty/partial translation (e.g. a reasoning model that
                                        # ran out of tokens): fall back to the keyword translator,
                                        # which never returns CJK text.
                                        eng_query = llm_client.translate_search_query_to_english(query)
                                    if eng_query:
                                        query = eng_query
                                        logger.info(f"Pre-translated to English: {query}")

                                translated_query = llm_client.translate_query_to_boolean(query)
                                if translated_query and translated_query.strip():
                                    query = translated_query.strip()
                                    set_progress((0, 1, "", f"AI Translated: {query}"))
                                else:
                                    logger.warning(
                                        "AI Search returned empty result, falling back to original query"
                                    )
                                    set_progress(
                                        (
                                            0,
                                            1,
                                            "",
                                            "⚠️ AI Search returned empty. Using original query.",
                                        )
                                    )
                            except Exception as e:
                                logger.error(f"Error executing AI search: {e}")
                                set_progress(
                                    (
                                        0,
                                        1,
                                        "",
                                        f"AI Translation Failed: {e}. Using original query.",
                                    )
                                )
                    else:
                        # Mandatory English translation for non-English queries.
                        # Use translate_to_english() (faithful, no boolean operators) so the
                        # resulting query is equivalent to the user typing the same concept in
                        # English — producing the same article count from PubTator3.
                        if detected_lang != "English" and (
                            llm_client.client or llm_client.anthropic_client
                        ):
                            set_progress(
                                (
                                    0,
                                    1,
                                    "",
                                    f"Translating {detected_lang} query to English for PubTator3...",
                                )
                            )
                            try:
                                # Keyword translation, not a sentence: PubTator3 free-text
                                # search needs (roughly) every word to match, so a translated
                                # question ("How does X ... through Y to achieve Z?") returns
                                # far fewer articles than the same concepts typed in English.
                                translated_query = llm_client.translate_search_query_to_english(query)
                                if translated_query and translated_query != query:
                                    query = translated_query
                                    set_progress((0, 1, "", f"Translated: {query}"))
                            except Exception as e:
                                logger.error(f"Error executing translation: {e}")
                                set_progress(
                                    (
                                        0,
                                        1,
                                        "",
                                        f"Translation Failed: {e}. Using original query.",
                                    )
                                )
                    if contains_cjk(query):
                        # Last line of defence: PubTator3 returns 0 articles for CJK text.
                        cleaned = keywordize_search_query(strip_cjk_glosses(query))
                        if not cleaned:
                            raise ValueError(
                                f"Could not translate the {detected_lang} query to English. "
                                "Check the LLM settings, or add the English terms to the query."
                            )
                        logger.warning("Removed untranslated CJK text from query: %r -> %r", query, cleaned)
                        query = cleaned
                    if mechanism_focus_toggle and query:
                        from netmedex.pubtator import with_mechanism_focus

                        query = with_mechanism_focus(query)
                        set_progress((0, 1, "", f"Mechanism focus: {query}"))
                    logger.info("Final PubTator query: %s", query)
                    pubtator_query = query

                elif input_type == "gene_list":
                    if not data_input or not data_input.strip():
                        raise EmptyInput("No genes provided")
                    
                    import re as _re
                    raw_genes = data_input.replace(',', '\n').split('\n')
                    terms = []
                    for g in raw_genes:
                        g = g.strip()
                        if not g:
                            continue
                        # Remove existing quotes to avoid double quoting
                        g = _re.sub(r'^["\']|["\']$', '', g)
                        terms.append(f'"{g}"')
                        
                    if not terms:
                        raise EmptyInput("No valid genes provided")
                        
                    query = f"({' OR '.join(terms)}) AND @GENE"
                    logger.info("Final Gene list PubTator query: %s", query)
                    pubtator_query = query

                elif input_type == "pmids":
                    pmid_list = load_pmids(data_input, load_from="string")
                elif input_type == "pmid_file":
                    if not pmid_file_data:
                        raise EmptyInput("No PMID file uploaded")
                    _, decoded_content = decode_file_content(
                        pmid_file_data,
                        MAX_PMID_UPLOAD_BYTES,
                        "PMID list",
                    )
                    decoded_content = decoded_content.replace("\n", ",")
                    pmid_list = load_pmids(decoded_content, load_from="string")

                if pmid_list:
                    input_pmid_count = len(pmid_list)

                queue = Queue()
                threading.excepthook = custom_hook

                effective_query_holder = [query]

                def run_pubtator_and_save():
                    import json as _json
                    from webapp.llm import relax_boolean_query

                    active_q = effective_query_holder[0]
                    result = None
                    first_err = None
                    try:
                        result = PubTatorAPI(
                            query=active_q,
                            pmid_list=pmid_list,
                            sort=sort_by,
                            max_articles=max_articles,
                            full_text=full_text,
                            queue=queue,
                        ).run()
                    except NoArticles as exc:
                        first_err = exc

                    cur_count = len(result.articles) if result and getattr(result, "articles", None) else 0
                    if input_type == "query" and active_q and _allow_query_relaxation(
                        cur_count, supplement=bool(parent_path)
                    ):
                        relaxed_q = relax_boolean_query(active_q)
                        if relaxed_q and relaxed_q != active_q:
                            logger.info(
                                "Low recall (%d articles) for query; retrying with relaxed boolean query: %s",
                                cur_count,
                                relaxed_q,
                            )
                            try:
                                relaxed_res = PubTatorAPI(
                                    query=relaxed_q,
                                    pmid_list=pmid_list,
                                    sort=sort_by,
                                    max_articles=max_articles,
                                    full_text=full_text,
                                    queue=queue,
                                ).run()
                                if len(relaxed_res.articles) > cur_count:
                                    result = relaxed_res
                                    active_q = relaxed_q
                                    effective_query_holder[0] = relaxed_q
                                    first_err = None
                            except NoArticles:
                                pass

                    if result is None:
                        raise first_err if first_err is not None else NoArticles("No articles found")

                    with open(savepath["pubtator"], "w") as f:
                        f.write(
                            result.to_pubtator_str(
                                annotation_use_identifier_name=use_mesh,
                                # Recorded as ##QUERY / ##PUBTATOR-QUERY headers so a
                                # network built from this file later knows its query.
                                query=data_input if input_type in ("query", "gene_list") else None,
                                pubtator_query=active_q,
                            )
                        )
                    # Also save raw BioC-JSON (retains journal/date/authors for RIS export and download)
                    if result.raw_biocjson and savepath.get("biocjson"):
                        with open(savepath["biocjson"], "w", encoding="utf-8") as f:
                            _json.dump(result.raw_biocjson, f, ensure_ascii=False)

                job = threading.Thread(
                    target=run_thread_with_error_notification(run_pubtator_and_save, queue),
                )
                set_progress((0, 1, "", "(Step 1/2) Finding articles..."))

                job.start()
                while True:
                    progress = queue.get()
                    if progress is None:
                        break
                    status, n, total = progress.split("/")
                    if status.startswith("search"):
                        status_msg = "(Step 1/2) Finding articles..."
                    elif status == "get":
                        status_msg = "(Step 2/2) Retrieving articles..."
                    else:
                        status_msg = ""
                    progress_bar_msg = f"{n}/{total}"
                    set_progress((int(n), int(total), progress_bar_msg, status_msg))

                query = effective_query_holder[0]
                if _exception_type is not None:
                    known_exceptions = (
                        EmptyInput,
                        NoArticles,
                        UnsuccessfulRequest,
                        RetryableError,
                    )
                    if issubclass(_exception_type, known_exceptions):
                        if issubclass(_exception_type, NoArticles) and query:
                            logger.info(f"No articles found for query: {query}")
                        exception_msg = str(_exception_msg)
                    else:
                        logger.error(
                            f"Unexpected error in pipeline: {_exception_msg}", exc_info=True
                        )
                        exception_msg = f"An unexpected error occurred: {str(_exception_msg)}"
                    set_progress((1, 1, "", exception_msg))
                    return (
                        no_update,
                        weight,
                        False,
                        no_update,
                        no_update,
                        no_update,
                        {"articles": 0, "nodes": 0, "edges": 0},
                        no_update,  # keep existing session-language
                        no_update,  # keep existing tab
                        html.Div(
                            dbc.Alert(exception_msg, color="danger", dismissable=True),
                            className="mt-3",
                        ),
                        no_update,
                        no_update,
                        no_update,  # twohop-highlight-paths
                    )

                job.join()
                if parent_path:
                    requested_query = pubtator_query
                    pubtator_query = effective_query_holder[0]
            elif source == "file":
                if not pubtator_file_data:
                    raise EmptyInput("No PubTator file uploaded")
                content_type, decoded_content = decode_file_content(
                    pubtator_file_data,
                    MAX_PUBTATOR_UPLOAD_BYTES,
                    "PubTator/BioC-JSON file",
                )
                stripped_content = decoded_content.lstrip()
                filename_lower = (pubtator_filename or "").lower()
                is_biocjson_upload = (
                    "json" in content_type.lower()
                    or filename_lower.endswith(".json")
                    or filename_lower.endswith(".biocjson")
                    or stripped_content.startswith("{")
                )

                if is_biocjson_upload and savepath.get("biocjson"):
                    with open(savepath["biocjson"], "w", encoding="utf-8") as f:
                        f.write(decoded_content)
                    if os.path.exists(savepath["pubtator"]):
                        try:
                            os.remove(savepath["pubtator"])
                        except OSError:
                            pass
                else:
                    with open(savepath["pubtator"], "w") as f:
                        f.write(decoded_content)
                    if savepath.get("biocjson") and os.path.exists(savepath["biocjson"]):
                        try:
                            os.remove(savepath["biocjson"])
                        except OSError:
                            pass

            set_progress((0, 1, "0/1", "Generating network..."))

            # Semantic Analysis: Parse collection first to get article count
            llm_for_graph = llm_client if edge_method == "semantic" else None

            # Relation-direction verification (v1.4): an optional second LLM pass that checks
            # directional semantic edges against their evidence quote, catching direction-reversal
            # errors the first extraction pass can still make. Only meaningful for semantic edges.
            verify_relations = "enabled" in (relation_verification_toggle or [])
            verifier_llm_for_graph = None
            if verify_relations and edge_method == "semantic":
                verifier_provider = (relation_verifier_provider or "").strip().lower()
                normalized_main_provider = (llm_provider or "openai").strip().lower()
                if not verifier_provider or verifier_provider == normalized_main_provider:
                    # No distinct provider requested -- reuse the already-initialized main
                    # client (optionally with a different model; same credentials either way).
                    resolved_verifier_model = (
                        relation_verifier_custom_model
                        if relation_verifier_model == "custom"
                        else relation_verifier_model
                    )
                    _stale_cloud_prefixes = (
                        "gpt-4",
                        "gpt-5",
                        "o1",
                        "o3",
                        "o4",
                        "claude-",
                        "gemini-",
                        "openai/",
                    )
                    _verifier_m_lower = str(resolved_verifier_model or "").strip().lower()
                    if normalized_main_provider == "local" and _verifier_m_lower.startswith(
                        _stale_cloud_prefixes
                    ):
                        logger.warning(
                            f"Ignoring stale cloud verifier model '{resolved_verifier_model}' for local provider; reusing main model '{llm_for_graph.model}'."
                        )
                        verifier_llm_for_graph = llm_for_graph
                    elif resolved_verifier_model and resolved_verifier_model != llm_for_graph.model:
                        candidate_verifier = LLMClient()
                        candidate_verifier.initialize_client(
                            provider=normalized_main_provider,
                            api_key=llm_for_graph.api_key,
                            base_url=llm_for_graph.base_url,
                            model=resolved_verifier_model,
                        )
                        verifier_llm_for_graph = candidate_verifier
                    else:
                        verifier_llm_for_graph = llm_for_graph
                else:
                    resolved_verifier_model = (
                        relation_verifier_custom_model
                        if relation_verifier_model == "custom"
                        else relation_verifier_model
                    )
                    candidate_verifier = LLMClient()
                    initialize_llm_client_from_settings(
                        candidate_verifier,
                        provider=verifier_provider,
                        openai_api_key=relation_verifier_api_key,
                        openai_model=resolved_verifier_model,
                        google_api_key=relation_verifier_api_key,
                        google_model=resolved_verifier_model,
                        local_base_url=relation_verifier_base_url,
                        local_model=resolved_verifier_model,
                        openrouter_api_key=relation_verifier_api_key,
                        openrouter_model=resolved_verifier_model,
                        nvidia_api_key=relation_verifier_api_key,
                        nvidia_nim_base_url=relation_verifier_base_url,
                        nvidia_model=resolved_verifier_model,
                        groq_api_key=relation_verifier_api_key,
                        groq_model=resolved_verifier_model,
                        anthropic_api_key=relation_verifier_api_key,
                        anthropic_model=resolved_verifier_model,
                    )
                    if candidate_verifier.client or candidate_verifier.anthropic_client:
                        verifier_llm_for_graph = candidate_verifier
                    else:
                        logger.warning(
                            f"Relation verification requested provider '{verifier_provider}' but "
                            "no API key was entered for it in the Verifier Provider section -- "
                            "falling back to the main LLM client as the verifier."
                        )
                        verifier_llm_for_graph = llm_for_graph

            if edge_method == "semantic":
                # Ensure session directory exists
                if not os.path.exists(savepath["pubtator"]):
                    return (
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,  # tab
                        html.Div(
                            dbc.Alert(
                                "⚠️ Session data has expired. Please re-run the search to continue.",
                                color="warning",
                                dismissable=True,
                            ),
                            className="mt-3",
                        ),
                        no_update,
                        no_update,
                        no_update,  # twohop-highlight-paths
                    )

                # Parse early to show accurate progress
                collection = PubTatorIO.parse(savepath["pubtator"])
                total_articles = len(collection.articles)
                if total_articles == 0:
                    raise NoArticles(
                        "No valid PubTator articles found. If you uploaded a NetMedEx Graph (.pkl) file, "
                        "please select 'Graph File (.pkl)' as the Source."
                    )

                # Define progress callback for semantic analysis
                def progress_callback(current, total, status, error):
                    """Callback to update progress during semantic analysis"""
                    logger.info(
                        f"Progress callback: current={current}, total={total}, status={status}, error={error}"
                    )
                    if error:
                        short_error = str(error).split("\n", 1)[0]
                        set_progress(
                            (
                                current,
                                total_articles,
                                f"{current}/{total_articles}",
                                f"⚠️ Skipped one article: {short_error} (continuing)",
                            )
                        )
                    else:
                        set_progress(
                            (
                                current,
                                total_articles,
                                f"{current}/{total_articles}",
                                _ai_progress_label(f"Semantic Analysis: {status}"),
                            )
                        )

                # "2-3 seconds per article" was calibrated against small/cloud
                # models. A large local model (e.g. a 120B Ollama model) has been
                # measured taking ~90s/article on modest hardware -- 30-40x that --
                # so give local users a much wider, honest estimate instead of one
                # that will look badly wrong the moment the run passes 30 seconds.
                time_estimate = (
                    "this can take from under a minute to 10+ minutes for a large "
                    "local model, depending on your hardware"
                    if llm_provider == "local"
                    else "this may take 2-3 seconds per article"
                )
                set_progress(
                    (
                        0,
                        total_articles,
                        f"0/{total_articles}",
                        f"Starting semantic analysis for {total_articles} articles ({time_estimate})...",
                    )
                )
            else:
                # For non-semantic methods, parse later
                collection = None
                # Progress for citation fetching and for co-mention extraction,
                # which takes tens of seconds on large searches.
                def progress_callback(current, total, status, error):
                    if status == "fetching citation counts":
                        message = f"📚 Fetching citation counts: {current}/{total}..."
                    elif status == "extracting co-mentions":
                        message = f"Extracting entities and co-mentions: {current}/{total} articles"
                    else:
                        message = status
                    set_progress((current, total, f"{current}/{total}", message))

            graph_builder = PubTatorGraphBuilder(
                node_type=node_type,
                edge_method=edge_method,
                llm_client=llm_for_graph,
                semantic_threshold=semantic_threshold,
                progress_callback=progress_callback,
                fetch_citations=fetch_citations,
                verify_relations=verify_relations,
                verifier_llm_client=verifier_llm_for_graph,
            )
            graph_builder._citation_summary = None  # initialize

            # Parse collection if not already done
            if collection is None:
                # Prefer BioC-JSON if available to preserve metadata (journal, authors, etc.)
                if not os.path.exists(savepath.get("biocjson", "")) and not os.path.exists(
                    savepath["pubtator"]
                ):
                    return (
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,
                        no_update,  # tab
                        html.Div(
                            dbc.Alert(
                                "⚠️ Session data has expired. Please re-run the search to continue.",
                                color="warning",
                                dismissable=True,
                            ),
                            className="mt-3",
                        ),
                        no_update,
                        no_update,
                        no_update,  # twohop-highlight-paths
                    )

                if os.path.exists(savepath.get("biocjson", "")):
                    collection = PubTatorIO.parse(savepath["biocjson"])
                else:
                    collection = PubTatorIO.parse(savepath["pubtator"])

            graph_builder.add_collection(
                collection, query=data_input if input_type == "query" else None
            )

            # Show citation summary if we fetched citation data
            if fetch_citations and graph_builder._citation_summary:
                cs = graph_builder._citation_summary
                set_progress(
                    (
                        cs["total"],
                        cs["total"],
                        f"{cs['total']}/{cs['total']}",
                        f"✅ Citations fetched: {cs['with_count']}/{cs['total']} articles have citation data.",
                    )
                )

            # Show building progress
            if edge_method == "semantic":
                set_progress((1, 1, "", "Building graph structure..."))

            # Calculate and apply citation-based weights if fetched
            pmid_weights = None
            if fetch_citations:
                set_progress((1, 1, "", "Calculating citation-normalized weights..."))
                pmid_weights = graph_builder.calculate_citation_weights()

            set_progress((1, 1, "", "Building network (edge weights)..."))
            G = graph_builder.build(
                pmid_weights=pmid_weights,
                weighting_method=weighting_method,
                # The query actually sent to PubTator3 (AI search / translation)
                # also names the topic nodes for NPMI weighting.
                question_texts=[pubtator_query] if pubtator_query else None,
                edge_weight_cutoff=0,
                community=False,
                max_edges=0,
                # Positions come from rebuild_graph on the filtered graph.
                with_layout=False,
            )

            # ----------------------------------------------------------------
            # SAPBERT KG NORMALIZATION (NEW in v1.1)
            # ----------------------------------------------------------------
            if "enabled" in (normalization_toggle or []) and llm_client.client:
                logger.info("Executing sapBERT Knowledge Graph normalization...")
                set_progress((1, 1, "", _ai_progress_label("Normalizing Knowledge Graph...")))

                # Use a wrapper for progress reporting during normalization
                def norm_progress_cb(current, total, status, error):
                    if error:
                        set_progress(
                            (
                                current,
                                total,
                                f"{current}/{total}",
                                f"⚠️ Normalization warning: {error}",
                            )
                        )
                    else:
                        set_progress(
                            (
                                current,
                                total,
                                f"{current}/{total}",
                                _ai_progress_label(f"Normalizing Knowledge Graph: {status}"),
                            )
                        )

                G = normalize_knowledge_graph(
                    G, llm_client, threshold=0.96, progress_callback=norm_progress_cb
                )
            # ----------------------------------------------------------------

            # Keeping track of the graph's metadata
            G.graph["is_community"] = True if community else False
            G.graph["max_edges"] = max_edges
            G.graph["query"] = data_input
            G.graph["input_type"] = input_type
            G.graph["language"] = (
                detected_language  # Persist so Chat restores the correct reply language
            )
            # A PubTator file: take the query from its ##QUERY headers (files saved
            # by NetMedEx); otherwise ask the LLM to infer one from the articles,
            # recorded as an inferred query for reference only.
            file_query = file_pubtator_query = inferred_query = None
            file_top_entities = None
            if source == "file":
                kv = parse_kv_headers(read_file_headers(savepath["pubtator"]))
                file_query = kv.get(QUERY_HEADER)
                file_pubtator_query = kv.get(PUBTATOR_QUERY_HEADER)
                if not file_query and not file_pubtator_query:
                    entity_names = top_entity_names(G, 15)
                    titles = list((G.graph.get("pmid_title") or {}).values())
                    if llm_client.client or llm_client.anthropic_client:
                        set_progress(
                            (1, 1, "", _ai_progress_label("Inferring a search query from the articles..."))
                        )
                        inferred_query = llm_client.infer_search_query_from_articles(
                            titles, entity_names
                        ) or None
                    if not inferred_query:
                        file_top_entities = ", ".join(entity_names[:10]) or None

            llm_used_for = []
            if inferred_query:
                llm_used_for.append("query inference")
            if source == "api" and input_type == "query":
                if ai_search_toggle:
                    llm_used_for.append("AI search")
                elif detected_language != "English":
                    llm_used_for.append("query translation")
            if edge_method == "semantic":
                llm_used_for.append("relation extraction")
            if "enabled" in (normalization_toggle or []) and llm_client.client:
                llm_used_for.append("normalization")
            uses_llm = bool(llm_used_for)
            record_provenance(
                G,
                source=source,
                pubtator_filename=pubtator_filename if source == "file" else None,
                input_type=input_type if source == "api" else None,
                user_query=(
                    data_input
                    if source == "api" and input_type in ("query", "gene_list")
                    else file_query
                ),
                pubtator_query=pubtator_query or file_pubtator_query,
                query_origin="file header" if (file_query or file_pubtator_query) else None,
                inferred_query=inferred_query,
                inferred_from_articles=len(G.graph.get("pmid_title") or {}) if inferred_query else None,
                top_entities=file_top_entities,
                num_input_pmids=input_pmid_count,
                ai_search=bool(ai_search_toggle) if source == "api" and input_type == "query" else None,
                query_language=detected_language if source == "api" and input_type == "query" else None,
                sort_by=sort_by if source == "api" else None,
                max_articles=max_articles if source == "api" else None,
                full_text=full_text if source == "api" else None,
                use_mesh=use_mesh,
                fetch_citations=fetch_citations,
                node_type=node_type,
                edge_method=edge_method,
                semantic_threshold=semantic_threshold if edge_method == "semantic" else None,
                llm_provider=llm_provider if uses_llm else None,
                llm_model=getattr(llm_client, "model", None) if uses_llm else None,
                llm_used_for=", ".join(llm_used_for) or None,
                relation_verification=verify_relations if edge_method == "semantic" else None,
                verifier_model=getattr(verifier_llm_for_graph, "model", None)
                if verify_relations and edge_method == "semantic"
                else None,
                normalization="enabled" in (normalization_toggle or []) and bool(llm_client.client),
                weighting_method=weighting_method,
                network_profile=network_profile_value or None,
                num_articles=len(G.graph.get("pmid_title") or {}),
                num_nodes=G.number_of_nodes(),
                num_edges=G.number_of_edges(),
            )

            if requested_query and requested_query != pubtator_query:
                G.graph["requested_pubtator_query"] = requested_query
            set_progress((1, 1, "", "Saving graph..."))
            # No HTML here: the Export button regenerates output.html from the
            # current view, and writing it for the unfiltered graph cost ~8 s
            # (80 MB on a 1,100-article search).
            save_graph(G, savepath["graph"], "pickle")

            # Calculate statistics for display
            num_articles = len(G.graph["pmid_title"]) if G.graph.get("pmid_title") else 0
            num_nodes = G.number_of_nodes() if G else 0
            num_edges = G.number_of_edges() if G else 0
            semantic_stats = G.graph.get("semantic_stats", {})
            semantic_failed = int(semantic_stats.get("failed_articles", 0))
            semantic_total = int(semantic_stats.get("total_articles", 0))
            semantic_api_errors = int(semantic_stats.get("api_errors", 0))
            semantic_parse_failures = int(semantic_stats.get("parse_failures", 0))
            semantic_relaxed_recoveries = int(semantic_stats.get("relaxed_recoveries", 0))
            semantic_compact_retries = int(semantic_stats.get("compact_retries", 0))
            semantic_coverage_passes = int(semantic_stats.get("coverage_passes", 0))
            semantic_coverage_expansions = int(semantic_stats.get("coverage_expansions", 0))
            semantic_dropped_threshold = int(semantic_stats.get("dropped_by_threshold", 0))
            semantic_dropped_invalid_nodes = int(semantic_stats.get("dropped_invalid_nodes", 0))
            semantic_provider = (
                getattr(llm_client, "provider", "") if edge_method == "semantic" else ""
            )
            semantic_model = getattr(llm_client, "model", "") if edge_method == "semantic" else ""

            warning_output = ""
            if edge_method == "semantic" and semantic_total > 0 and semantic_failed > 0:
                warning_output = html.Div(
                    dbc.Alert(
                        [
                            html.Div(
                                f"Semantic analysis completed with partial failures: "
                                f"{semantic_failed}/{semantic_total} articles failed due to LLM/API errors. "
                                "Graph was still generated from successful articles."
                            ),
                            html.Hr(),
                            html.Div(
                                (
                                    f"Diagnostics: provider={semantic_provider}, model={semantic_model}, "
                                    f"api_errors={semantic_api_errors}, "
                                    f"parse_failures={semantic_parse_failures}, "
                                    f"relaxed_recoveries={semantic_relaxed_recoveries}, "
                                    f"compact_retries={semantic_compact_retries}, "
                                    f"coverage_passes={semantic_coverage_passes}, "
                                    f"coverage_expansions={semantic_coverage_expansions}, "
                                    f"dropped_threshold={semantic_dropped_threshold}, "
                                    f"dropped_invalid_nodes={semantic_dropped_invalid_nodes}"
                                ),
                                className="small mb-0",
                            ),
                        ],
                        color="warning",
                        dismissable=True,
                    ),
                    className="mt-3",
                )
            if edge_method == "semantic" and num_edges == 0:
                warning_output = html.Div(
                    dbc.Alert(
                        [
                            html.Div(
                                "Semantic analysis completed but no semantic edges were generated. "
                                "This usually means most LLM calls failed or confidence filtering removed all relations. "
                                "Try a smaller query, different model, or lower semantic threshold."
                            ),
                            html.Hr(),
                            html.Div(
                                (
                                    f"Diagnostics: provider={semantic_provider}, model={semantic_model}, "
                                    f"api_errors={semantic_api_errors}, "
                                    f"parse_failures={semantic_parse_failures}, "
                                    f"relaxed_recoveries={semantic_relaxed_recoveries}, "
                                    f"compact_retries={semantic_compact_retries}, "
                                    f"coverage_passes={semantic_coverage_passes}, "
                                    f"coverage_expansions={semantic_coverage_expansions}, "
                                    f"dropped_threshold={semantic_dropped_threshold}, "
                                    f"dropped_invalid_nodes={semantic_dropped_invalid_nodes}"
                                ),
                                className="small mb-0",
                            ),
                        ],
                        color="warning",
                        dismissable=True,
                    ),
                    className="mt-3",
                )
            elif edge_method == "semantic":
                warning_output = html.Div(
                    dbc.Alert(
                        html.Div(
                            (
                                f"Semantic diagnostics: provider={semantic_provider}, model={semantic_model}, "
                                f"api_errors={semantic_api_errors}, "
                                f"parse_failures={semantic_parse_failures}, "
                                f"relaxed_recoveries={semantic_relaxed_recoveries}, "
                                f"compact_retries={semantic_compact_retries}, "
                                f"coverage_passes={semantic_coverage_passes}, "
                                f"coverage_expansions={semantic_coverage_expansions}, "
                                f"dropped_threshold={semantic_dropped_threshold}, "
                                f"dropped_invalid_nodes={semantic_dropped_invalid_nodes}"
                            ),
                            className="small mb-0",
                        ),
                        color="info",
                        dismissable=True,
                    ),
                    className="mt-3",
                )

            from webapp.callbacks.graph_update import build_pmid_citation_dict

            pmid_citation_dict = build_pmid_citation_dict(G)
            write_session_meta(
                savepath,
                kind="supplement" if parent_path else ("search" if source == "api" else "file"),
                parent_token=current_token if parent_path else None,
                query=(data_input or "").strip() or None,
                label=None if source == "api" else (pubtator_filename or "Uploaded file"),
                pubtator_query=pubtator_query,
                language=detected_language,
                source=source,
                input_type=input_type,
                sort_by=sort_by,
                max_articles=max_articles,
                edge_method=edge_method,
                weighting_method=weighting_method,
                node_type=node_type,
                ai_search=ai_search_toggle,
                semantic_threshold=semantic_threshold,
                max_edges=max_edges,
                stats={"articles": num_articles, "nodes": num_nodes, "edges": num_edges},
            )
            if parent_path:
                set_progress((1, 1, "", "NEXIA · Integrating network and reviewing new evidence…"))
                G, totals, session_token = finish(
                    parent_path, pending, G, session_token, data_input.strip(), llm_client
                )
                num_articles, num_nodes, num_edges = (totals[k] for k in ("articles", "nodes", "edges"))
                detected_language = G.graph["language"]
                pmid_citation_dict = build_pmid_citation_dict(G)
            return (
                cy_container_visibility.visible,
                weight,
                True,
                G.graph["pmid_title"],
                pmid_citation_dict,
                session_token,
                {"articles": num_articles, "nodes": num_nodes, "edges": num_edges},
                detected_language,
                "graph",  # Switch to Graph tab
                warning_output,
                G.graph["query"] if parent_path else no_update,
                no_update,
                [],  # clear twohop highlights from previous session
            )

        except Exception as e:
            logger.error(f"Unexpected error in run_pubtator3_api: {e}", exc_info=True)
            set_progress((1, 1, "", f"❌ Internal Error: {str(e)}"))
            return (
                no_update,
                weight,
                False,
                no_update,
                no_update,
                no_update,
                {"articles": 0, "nodes": 0, "edges": 0},
                no_update,  # keep existing session-language
                no_update,  # keep existing tab
                html.Div(
                    dbc.Alert(
                        f"An unexpected error occurred: {str(e)}",
                        color="danger",
                        dismissable=True,
                    ),
                    className="mt-3",
                ),
                no_update,
                no_update,
                no_update,  # twohop-highlight-paths
            )
