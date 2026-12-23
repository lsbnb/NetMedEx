import json
import logging
import os
import pickle
import time

from dash import (
    ALL,
    ClientsideFunction,
    Input,
    Output,
    State,
    callback_context,
    clientside_callback,
    html,
    no_update,
)
import dash_bootstrap_components as dbc

from netmedex.cytoscape_js import create_cytoscape_js
from webapp.callbacks.graph_utils import load_graph_cached, rebuild_graph
from webapp.callbacks.node_connect import question_bridge_panel
from webapp.utils import SessionPathError, resolve_session_savepath

logger = logging.getLogger(__name__)


def build_pmid_citation_dict(graph_obj):
    import re as _re

    pmid_metadata = graph_obj.graph.get("pmid_metadata", {}) if graph_obj is not None else {}
    out = {}
    for pmid, meta in pmid_metadata.items():
        if not isinstance(meta, dict):
            continue
        m_yr = _re.search(r"(\d{4})", str(meta.get("date") or ""))
        out[str(pmid)] = {
            "year": m_yr.group(1) if m_yr else None,
            "citations": meta.get("citation_count"),
        }
    return out


def run_layout(config):
    """A layout Dash always applies: the cy component diffs the layout prop
    shallowly and no longer re-runs it on element changes (autoRefreshLayout
    off), so every rebuild sends a fresh object."""
    return {**config, "_run": time.time()}


def get_layout_config(layout_name, node_repulsion=90000, node_count=0, has_compound=False):
    """
    Get optimized layout configuration based on layout name.
    Targeting better visualization for compound/community graphs and viewport fitting.
    """
    if node_count == 0:
        return {"name": "preset", "fit": True, "padding": 60}

    # When compound parent nodes exist (community mode), geometric layouts like circle or
    # concentric crash Cytoscape.js because compound nodes lack standalone coordinates.
    # Safely fallback to fcose in compound mode.
    if has_compound and layout_name in ("circle", "concentric", "breadthfirst", "grid"):
        layout_name = "fcose"

    if layout_name == "fcose":
        # Adaptive parameters: prevent browser freeze on dense graphs
        if node_count > 500:
            logger.info(
                "Large graph (%s nodes): using preset layout to avoid expensive client-side fCoSE",
                node_count,
            )
            return {"name": "preset", "fit": True, "padding": 60}
        elif node_count > 250:
            separation = 135
            iterations = 550
            ideal_edge_len = 155
            gravity = 0.10
            # "fast" is not a valid cytoscape-fcose quality value (only
            # "draft"/"default"/"proof" are). It silently fell through to the
            # same code path as "proof", which calls an internal
            # relocateComponent() step that crashes on graphs with small
            # disconnected components (Object.keys on an undefined
            # componentResult) — confirmed by reproducing the exact browser
            # stack trace in a headless cytoscape+cytoscape-fcose run.
            quality = "default"
            include_labels = True
        elif node_count > 100:
            separation = 145
            iterations = 900
            ideal_edge_len = 170
            gravity = 0.09
            quality = "default"
            include_labels = True
        else:
            separation = 155
            iterations = 1200
            ideal_edge_len = 185
            gravity = 0.08
            quality = "default"
            include_labels = True

        return {
            "name": "fcose",
            "quality": quality,
            "randomize": False,  # Use pre-calculated backend positions to prevent heavy browser CPU freeze
            "animate": False,
            "fit": True,
            "padding": 60,
            "nodeSeparation": separation,
            "nodeRepulsion": max(node_repulsion, 10000) if node_repulsion else 90000,
            "idealEdgeLength": ideal_edge_len,
            "edgeElasticity": 0.45,
            "nestingFactor": 0.8,
            "gravity": gravity,
            "gravityRange": 3.0,
            "numIter": iterations,
            "tile": True,
            "tilingPaddingVertical": 80,
            "tilingPaddingHorizontal": 80,
            "uniformNodeDimensions": False,
            "sampleSize": 25,
            "nodeDimensionsIncludeLabels": include_labels,
        }
    if layout_name == "cose":
        return {
            "name": "cose",
            "idealEdgeLength": 140,
            "nodeOverlap": 24,
            "refresh": 20,
            "fit": True,
            "padding": 60,
            "randomize": False,
            "componentSpacing": 90,
            "nodeRepulsion": node_repulsion if node_repulsion else 35000,
            "edgeElasticity": 100,
            "nestingFactor": 1.2,
            "gravity": 0.25,
            "numIter": 1500,
            "initialTemp": 200,
            "coolingFactor": 0.95,
            "minTemp": 1.0,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "circle":
        spacing = (
            0.4 if node_count > 300 else (0.6 if node_count > 150 else (0.8 if node_count > 60 else 1.0))
        )
        return {
            "name": "circle",
            "fit": True,
            "padding": 60,
            "avoidOverlap": True,
            "spacingFactor": spacing,
            "animate": False,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "concentric":
        spacing = 0.5 if node_count > 200 else 0.8
        return {
            "name": "concentric",
            "fit": True,
            "padding": 60,
            "avoidOverlap": True,
            "minNodeSpacing": 30,
            "spacingFactor": spacing,
            "animate": False,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "pathway_lr":
        return {
            "name": "preset",
            "fit": True,
            "padding": 80,
            "animate": True,
        }
    if layout_name == "hierarchical":
        spacing = 0.8 if node_count > 200 else 1.25
        return {
            "name": "breadthfirst",
            "fit": True,
            "padding": 60,
            "directed": True,
            "circle": False,
            "avoidOverlap": True,
            "spacingFactor": spacing,
            "animate": False,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "breadthfirst":
        spacing = 0.6 if node_count > 200 else 1.0
        return {
            "name": "breadthfirst",
            "fit": True,
            "padding": 60,
            "directed": False,
            "avoidOverlap": True,
            "spacingFactor": spacing,
            "animate": False,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "grid":
        return {
            "name": "grid",
            "fit": True,
            "padding": 60,
            "avoidOverlap": True,
            "animate": False,
            "nodeDimensionsIncludeLabels": True,
        }
    if layout_name == "random":
        return {
            "name": "random",
            "fit": True,
            "padding": 60,
            "animate": False,
        }
    if layout_name == "preset":
        return {
            "name": "preset",
            "fit": True,
            "padding": 60,
            "animate": False,
        }
    return {
        "name": layout_name,
        "fit": True,
        "padding": 60,
        "animate": False,
    }


def callbacks(app):
    @app.callback(
        Output("cy", "layout", allow_duplicate=True),
        Output("node-degree", "value", allow_duplicate=True),
        Output("graph-cut-weight", "value", allow_duplicate=True),
        Output("confidence-threshold", "value"),
        Output("graph-node-search", "value"),
        Output("graph-visible-node-types", "value"),
        Output("graph-visible-edge-types", "value", allow_duplicate=True),
        Output("edge-label-toggle", "value"),
        Input("graph-reset-view-btn", "n_clicks"),
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        State("weighting-method", "value"),
        State("graph-visible-edge-types", "options"),
        prevent_initial_call=True,
    )
    def reset_graph_view(n_clicks, layout_name, node_repulsion, weighting_method,
                         edge_type_options):
        if not n_clicks:
            return no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update

        # Default cut weight depends on weighting method
        # Full range: the cutoff is no longer shown (Edge strength replaces it),
        # so it must not filter anything.
        default_cut = [0.0, 1.0] if weighting_method == "npmi" else [0, 20]

        # Reset layout (run it again to recalculate positions and fit)
        layout_config = get_layout_config(layout_name, node_repulsion)
        layout_config["fit"] = True

        # Reset node types to all
        default_node_types = [
            "Gene",
            "Disease",
            "Chemical",
            "Phenotype",
            "Pathway",
            "BiologicalProcess",
            "CellularComponent",
            "Species",
            "CellLine",
            "DNAMutation",
            "ProteinMutation",
            "SNP",
            "Community",
        ]
        # Every relation the graph actually has (options are built from the
        # rendered edges); a fixed list hid semantic relations such as
        # "upregulates" or "binds_to" that are not in it.
        default_edge_types = [
            o["value"] for o in (edge_type_options or []) if isinstance(o, dict) and "value" in o
        ] or [
            "activates",
            "promotes",
            "inhibits",
            "suppresses",
            "regulates",
            "treats",
            "causes",
            "associated_with",
            "interacts_with",
            "co_mention",
            "semantic",
            "node",
            "community",
        ]

        return (
            run_layout(layout_config),
            1,  # node-degree
            default_cut,  # graph-cut-weight
            0.0,  # confidence-threshold
            "",  # graph-node-search
            default_node_types,  # graph-visible-node-types
            default_edge_types,  # graph-visible-edge-types
            ["show_edge_labels"],  # edge-label-toggle
        )

    @app.callback(
        Output("progress", "value", allow_duplicate=True),
        Output("progress", "max"),
        Output("progress", "label", allow_duplicate=True),
        Output("progress-status", "children", allow_duplicate=True),
        Input("cy", "elements"),
        State("progress-status", "children"),
        prevent_initial_call=True,
    )
    def plot_cytoscape_graph(elements, progress):
        if elements:
            return 1, 1, "1/1", "Done"
        else:
            return 0, 1, "", ""

    clientside_callback(
        """
        function(is_disabled) {
            if (is_disabled) {
                // Return empty style to effectively hide the graph while keeping it technically mounted
                return {"visibility": "hidden", "height": "400px"};
            }
            // Once the search is done, the button is re-enabled. Unhide the graph and resize Cytoscape canvas.
            setTimeout(function() {
                window.dispatchEvent(new Event('resize'));
                var cyEl = document.getElementById('cy');
                if (cyEl && cyEl._cyto) {
                    try {
                        cyEl._cyto.resize();
                        cyEl._cyto.fit(undefined, 60);
                    } catch (e) {}
                }
            }, 200);
            return {"visibility": "visible", "height": "800px"};
        }
        """,
        Output("cy-graph-container", "style", allow_duplicate=True),
        Input("submit-button", "disabled"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("cy", "elements"),
        Output("cy", "layout"),
        Output("is-new-graph", "data", allow_duplicate=True),
        Output("memory-node-degree", "data"),
        Output("memory-graph-cut-weight", "data", allow_duplicate=True),
        Output("memory-cy-params", "data"),
        Output("memory-graph-layout", "data"),
        Output("memory-fcose-node-repulsion", "data"),
        Output("memory-confidence-threshold", "data"),
        Output("pmid-citation-dict", "data", allow_duplicate=True),
        Output("pmid-title-dict", "data", allow_duplicate=True),
        Output("question-bridges", "children"),
        Input("is-new-graph", "data"),
        Input("node-degree", "value"),
        Input("graph-cut-weight", "value"),
        Input("cy-params", "value"),
        Input("confidence-threshold", "value"),
        Input("graph-view-mode", "value"),
        Input("graph-reset-view-btn", "n_clicks"),
        State("memory-node-degree", "data"),
        State("memory-graph-cut-weight", "data"),
        State("memory-cy-params", "data"),
        State("memory-graph-layout", "data"),
        State("memory-fcose-node-repulsion", "data"),
        State("memory-confidence-threshold", "data"),
        State("cy-graph-container", "style"),
        State("current-session-path", "data"),
        State("weighting-method", "value"),
        State("graph-node-search", "value"),
        State("twohop-highlight-paths", "data"),
        State("cy", "selectedNodeData"),
        State("focus-shown-nodes", "data"),
        # The layout is applied by the Arrange toggle (in the browser), not by
        # re-laying out the whole network on the server; rebuilds still use it.
        State("graph-layout", "value"),
        State("fcose-node-repulsion", "value"),
        prevent_initial_call=True,
    )
    def update_graph(
        is_new_graph,
        new_node_degree,
        new_cut_weight,
        cy_params,
        new_confidence_threshold,
        view_mode,
        _reset_clicks,
        old_node_degree,
        old_cut_weight,
        old_cy_params,
        old_layout,
        old_repulsion,
        old_confidence_threshold,
        container_style,
        session_data,
        weighting_method,
        graph_node_search,
        twohop_highlight_paths,
        selected_node_data,
        focus_shown_nodes,
        graph_layout,
        node_repulsion,
    ):
        triggered = [t["prop_id"] for t in callback_context.triggered]
        view_mode = view_mode or "focus"
        view_changed = "graph-view-mode.value" in triggered
        reset_pressed = "graph-reset-view-btn.n_clicks" in triggered
        print(f"DEBUG: update_graph triggered by {triggered}")

        # Normalization
        if cy_params is None:
            cy_params = []
        if old_cy_params is None:
            old_cy_params = []
        if new_node_degree is None:
            new_node_degree = old_node_degree if old_node_degree is not None else 1
        if new_cut_weight is None:
            new_cut_weight = old_cut_weight if old_cut_weight is not None else [0, 20]
        if new_confidence_threshold is None:
            new_confidence_threshold = (
                old_confidence_threshold if old_confidence_threshold is not None else 0.0
            )

        try:
            savepath = resolve_session_savepath(session_data)
        except SessionPathError:
            return (
                no_update,
                no_update,
                False,
                new_node_degree,
                new_cut_weight,
                cy_params,
                graph_layout,
                node_repulsion,
                new_confidence_threshold,
                no_update,
                no_update,
                no_update,
            )

        show_community = "community" in cy_params

        # Use cutoff directly; backend already handles scaling mapping
        effective_cut_weight = new_cut_weight

        # Check triggers
        rebuild_needed = (
            is_new_graph
            or new_cut_weight != old_cut_weight
            or new_node_degree != old_node_degree
            or set(cy_params) != set(old_cy_params)
            or view_changed
            or reset_pressed
        )
        # Layout changes are applied in the browser by the Arrange toggle; a
        # filter change must not re-lay out the network because the dropdown
        # changed since the last rebuild.
        layout_changed = False

        # Avoid redundant reset cycles
        if (
            triggered == ["is-new-graph.data"]
            and not is_new_graph
            and not rebuild_needed
            and not layout_changed
        ):
            return (
                no_update,
                no_update,
                False,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
                no_update,
            )

        # When only layout/repulsion changed (topology unchanged)
        if not rebuild_needed and layout_changed:
            has_subnetwork_highlight = bool(
                (graph_node_search and str(graph_node_search).strip())
                or (twohop_highlight_paths and len(twohop_highlight_paths) > 0)
                or (selected_node_data and len(selected_node_data) > 0)
            )
            if has_subnetwork_highlight:
                # Subnetwork layout is handled entirely client-side on the highlighted nodes
                return (
                    no_update,
                    no_update,
                    False,
                    new_node_degree,
                    new_cut_weight,
                    cy_params,
                    graph_layout,
                    node_repulsion,
                    new_confidence_threshold,
                    no_update,
                    no_update,
                    no_update,
                )
            else:
                n_nodes = 100
                graph_path = savepath.get("graph") if savepath else None
                if graph_path and os.path.exists(graph_path):
                    try:
                        g_tmp = load_graph_cached(graph_path)
                        n_nodes = len(g_tmp.nodes)
                    except Exception:
                        pass
                if view_mode == "focus":
                    n_nodes = min(n_nodes, 100)  # a focus view is small: never "preset only"
                layout_config = get_layout_config(
                    graph_layout, node_repulsion, node_count=n_nodes, has_compound=show_community
                )
                return (
                    no_update,
                    run_layout(layout_config),
                    False,
                    new_node_degree,
                    new_cut_weight,
                    cy_params,
                    graph_layout,
                    node_repulsion,
                    new_confidence_threshold,
                    no_update,
                    no_update,
                    no_update,
                )

        if rebuild_needed:
            try:
                t0 = time.time()
                # Defensive check: Ensure graph path exists before trying to load it
                graph_path = savepath.get("graph")
                if not graph_path or not os.path.exists(graph_path):
                    print(f"ERROR: Graph file missing at {graph_path}. Session may have expired.")
                    # Return a clear error state for elements to trigger a potential UI alert
                    return (
                        [],  # Clear elements
                        no_update,
                        False,
                        new_node_degree,
                        new_cut_weight,
                        cy_params,
                        graph_layout,
                        node_repulsion,
                        new_confidence_threshold,
                        no_update,
                        no_update,
                        None,
                    )

                G = rebuild_graph(
                    new_node_degree,
                    effective_cut_weight,
                    format="html",
                    with_layout=True,
                    graph_path=graph_path,
                    community=show_community,
                    weighting_method=weighting_method,
                    # The evidence slider hides the weakest share of the semantic
                    # edges on screen in the browser. Removing edges here too (by
                    # their rank in the whole network) filtered twice, with two
                    # different bases, after every rebuild.
                    confidence_threshold=0.0,
                    view=view_mode,
                    # A filter change keeps the nodes the user added; a new graph,
                    # a view switch or Reset starts again from the question.
                    keep_nodes=(
                        set(focus_shown_nodes or [])
                        if view_mode == "focus"
                        and not (is_new_graph or view_changed or reset_pressed)
                        else None
                    ),
                )
                t_rebuild = time.time()

                preserve = False
                if is_new_graph and G.graph.get("supplement_rounds") and not show_community:
                    for _, data in G.nodes(data=True):
                        if data.get("previous_pos") is not None:
                            data["pos"] = data["previous_pos"]
                            preserve = True
                graph_json = create_cytoscape_js(G, style="dash")
                t_json = time.time()
                if G.graph.get("is_pruned"):
                    print(
                        f"WARNING: Graph was pruned for performance. Final Elements: {len(graph_json['elements']['nodes'])} nodes, {len(graph_json['elements']['edges'])} edges"
                    )

                elements = [*graph_json["elements"]["nodes"], *graph_json["elements"]["edges"]]
                n_nodes = len(graph_json["elements"]["nodes"])
                has_compound = show_community or any(
                    isinstance(el, dict) and el.get("data", {}).get("is_community")
                    for el in graph_json["elements"]["nodes"]
                )
                if preserve or G.graph.get("view") == "focus":
                    # Radial positions from question_focus: show them as computed.
                    layout_config = {"name": "preset", "fit": True, "padding": 60, "animate": False}
                else:
                    layout_config = get_layout_config(
                        graph_layout, node_repulsion, node_count=n_nodes, has_compound=has_compound
                    )
                logger.info(
                    "Graph update timing: rebuild=%.2fs cytoscape_json=%.2fs total_server=%.2fs nodes=%s edges=%s layout=%s",
                    t_rebuild - t0,
                    t_json - t_rebuild,
                    time.time() - t0,
                    n_nodes,
                    len(graph_json["elements"]["edges"]),
                    layout_config.get("name"),
                )
                pmid_citation_dict = build_pmid_citation_dict(G)
                pmid_title_dict = G.graph.get("pmid_title", {})

                # Ensure elements is at least an empty list, not None
                if elements is None:
                    elements = []

                return (
                    elements,
                    run_layout(layout_config),
                    False,
                    new_node_degree,
                    new_cut_weight,
                    cy_params,
                    graph_layout,
                    node_repulsion,
                    new_confidence_threshold,
                    pmid_citation_dict,
                    pmid_title_dict,
                    question_bridge_panel(G, elements, load_graph_cached(graph_path))
                    if G.graph.get("question_bridges") and view_mode == "focus" else None,
                )
            except Exception as e:
                print(f"ERROR in update_graph: {e}")
                import traceback

                traceback.print_exc()
                return (
                    no_update,
                    no_update,
                    False,
                    new_node_degree,
                    new_cut_weight,
                    cy_params,
                    graph_layout,
                    node_repulsion,
                    new_confidence_threshold,
                    no_update,
                    no_update,
                    no_update,
                )

        return (
            no_update,
            no_update,
            False,
            new_node_degree,
            new_cut_weight,
            cy_params,
            graph_layout,
            node_repulsion,
            new_confidence_threshold,
            no_update,
            no_update,
            no_update,
        )

    @app.callback(
        Output("community-toggle-status", "children"),
        Input("cy", "elements"),
        State("cy-params", "value"),
        prevent_initial_call=True,
    )
    def show_community_toggle_feedback(elements, cy_params):
        """Purely observational feedback for the "Show Communities" toggle.

        `_set_network_communities` (netmedex/graph.py) silently does nothing when
        Louvain finds at most one community for the current network -- no error,
        no visual change, so the toggle looks broken with no indication of why.
        Deliberately does not touch `update_graph`'s own Outputs (the app's most
        complex, highest-blast-radius callback) -- it only re-inspects the
        elements `update_graph` already produced, so it can never affect graph
        rendering itself, only this small status line.
        """
        if "community" not in (cy_params or []):
            return ""
        has_community_grouping = any(
            isinstance(el, dict) and el.get("data", {}).get("parent")
            for el in (elements or [])
        )
        if has_community_grouping:
            return ""
        return "ℹ️ Only one community detected in this network — nothing to group."

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="show_edge_info"),
        Output("edge-info-container", "style"),
        Output("edge-info", "children"),
        Input("cy", "selectedEdgeData"),
        State("cy", "tapEdgeData"),
        State("pmid-title-dict", "data"),
        State("pmid-citation-dict", "data"),
        prevent_initial_call=True,
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="show_node_info"),
        Output("node-info-container", "style"),
        Output("node-info", "children"),
        Input("cy", "selectedNodeData"),
        State("cy", "tapNodeData"),
        State("pmid-title-dict", "data"),
        State("pmid-citation-dict", "data"),
        prevent_initial_call=True,
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="apply_graph_visual_filters"),
        Output("cy", "stylesheet"),
        Input("confidence-threshold", "value"),
        Input("graph-node-search", "value"),
        Input("graph-visible-node-types", "value"),
        Input("cy", "elements"),
        Input("twohop-highlight-paths", "data"),
        Input("graph-visible-edge-types", "value"),
        Input("edge-label-toggle", "value"),
        Input("search-bridge-mode-toggle", "value"),
        Input("isolate-subnetwork-toggle", "value"),
        Input("graph-timeline-mode", "value"),
        Input("graph-year-range", "value"),
        Input("edge-recency-color-toggle", "value"),
        Input("cy", "selectedNodeData"),
        Input("supplement-only", "value"),
        State("cy", "stylesheet"),
        # Last batch added by Expand / Connect / Find Bridges / chat paths is marked.
        State("expand-node-history", "data"),
        prevent_initial_call=False,
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="sync_year_range_slider"),
        Output("graph-year-range", "min"),
        Output("graph-year-range", "max"),
        Output("graph-year-range", "value"),
        Output("graph-year-range", "marks"),
        Output("graph-year-range", "disabled"),
        Input("cy", "elements"),
        prevent_initial_call=False,
    )

    # Raw ids of the nodes the user added in Question focus (Expand / Connect):
    # not part of the question core, so a filter change keeps them. Core nodes
    # are re-derived from the question on every rebuild.
    clientside_callback(
        """
        function(elements) {
            if (!Array.isArray(elements)) return [];
            const ids = [];
            for (const el of elements) {
                const d = el && el.data;
                if (d && d.source === undefined && d.raw_node_id && !d.focus_core && !d.is_anchor) {
                    ids.push(String(d.raw_node_id));
                }
            }
            return ids;
        }
        """,
        Output("focus-shown-nodes", "data"),
        Input("cy", "elements"),
    )

    clientside_callback(
        """
        function(elements, viewMode, totals) {
            if (!Array.isArray(elements) || elements.length === 0) return "";
            let nodes = 0, anchors = 0;
            for (const el of elements) {
                const d = el && el.data;
                if (!d || d.source !== undefined || d.is_community) continue;
                nodes += 1;
                if (d.is_anchor) anchors += 1;
            }
            const total = (totals && totals.nodes) || 0;
            if ((viewMode || "focus") === "focus") {
                if (anchors === 0) {
                    return "No entity from the question matched this network, so the full network is shown.";
                }
                return [
                    {type: "Span", namespace: "dash_html_components", props: {className: "anchor-swatch"}},
                    anchors + " question " + (anchors === 1 ? "entity" : "entities") + " · " + nodes +
                    (total ? " of " + total : "") + " nodes shown. Add more with Expand Network or by tapping a node."
                ];
            }
            return "Full network: " + nodes + (total ? " of " + total : "") + " nodes after filters.";
        }
        """,
        Output("graph-view-status", "children"),
        Input("cy", "elements"),
        Input("graph-view-mode", "value"),
        Input("total-stats", "data"),
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="evidence_filter_status"),
        Output("confidence-threshold-status", "children"),
        Input("confidence-threshold", "value"),
        Input("cy", "elements"),
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="update_edge_relationship_options"),
        Output("graph-visible-edge-types", "options"),
        Output("graph-visible-edge-types", "value", allow_duplicate=True),
        Input("cy", "elements"),
        State("graph-visible-edge-types", "value"),
        State("graph-visible-edge-types", "options"),
        prevent_initial_call=True,
    )

    clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="handle_graph_layout_change"),
        Output("subnetwork-layout-trigger", "data"),
        Input("graph-layout", "value"),
        Input("fcose-node-repulsion", "value"),
        prevent_initial_call=True,
    )

    # The quick buttons show which preset (if any) the slider is on.
    clientside_callback(
        """
        function(value) {
            const base = "btn btn-sm py-0 px-2 mb-1 ";
            const cls = (v, color, extra) => base + (value === v ? "btn-" + color + " active" : "btn-outline-" + color) + extra;
            return [cls(1, "secondary", " me-1"), cls(2, "primary", " me-1"), cls(3, "success", "")];
        }
        """,
        Output("btn-degree-all", "className"),
        Output("btn-degree-backbone", "className"),
        Output("btn-degree-hubs", "className"),
        Input("node-degree", "value"),
    )

    @app.callback(
        Output("node-degree", "value", allow_duplicate=True),
        Input("btn-degree-all", "n_clicks"),
        Input("btn-degree-backbone", "n_clicks"),
        Input("btn-degree-hubs", "n_clicks"),
        prevent_initial_call=True,
    )
    def quick_set_node_degree(n_all, n_backbone, n_hubs):
        ctx = callback_context.triggered_id
        if ctx == "btn-degree-all":
            return 1
        elif ctx == "btn-degree-backbone":
            return 2
        elif ctx == "btn-degree-hubs":
            return 3
        return no_update

    def _render_duplicate_candidates(G):
        from netmedex.node_merge import find_duplicate_candidates

        reason_labels = {
            "rule:mirna_variant": "miRNA variant",
            "rule:species_ortholog": "ortholog",
            "rule:same_canonical_name": "same name",
            "rule:shared_alias": "shared alias",
        }
        cands = find_duplicate_candidates(G, max_pairs=15, include_auto=False)
        if not cands:
            return [html.Div("No ambiguous duplicates need review.", className="small text-muted")], "0"
        rows = []
        for idx, c in enumerate(cands):
            payload = json.dumps({"keep": c["keep"], "drop": c["drop"], "idx": idx})
            badge = reason_labels.get(c["reason"], c["reason"])
            rows.append(
                html.Div(
                    [
                        html.Div(
                            [
                                html.Strong(c["keep_name"], className="small"),
                                html.Span(f" ({c['keep_type']})", className="text-muted", style={"fontSize": "0.7rem"}),
                                html.Span(" ≈ ", className="text-muted small"),
                                html.Strong(c["drop_name"], className="small"),
                                html.Span(f" ({c['drop_type']})", className="text-muted", style={"fontSize": "0.7rem"}),
                                html.Span(badge, className="badge bg-info-subtle text-info-emphasis border ms-1", style={"fontSize": "0.65rem"}),
                            ],
                            className="flex-grow-1 min-w-0",
                            style={"overflowWrap": "anywhere"},
                        ),
                        dbc.Button(
                            "Merge",
                            id={"type": "merge-duplicate-btn", "pair": payload},
                            size="sm",
                            color="outline-primary",
                            className="py-0 px-2 flex-shrink-0",
                            style={"fontSize": "0.72rem"},
                        ),
                    ],
                    className="d-flex align-items-center justify-content-between gap-2 py-1 border-bottom",
                )
            )
        return rows, str(len(cands))

    @app.callback(
        Output("possible-duplicates-list", "children"),
        Output("possible-duplicates-count", "children"),
        Input("current-session-path", "data"),
        Input("possible-duplicates-status", "children"),
    )
    def update_possible_duplicates(session_data, _status):
        try:
            graph_path = resolve_session_savepath(session_data)["graph"]
            G = load_graph_cached(graph_path)
        except (SessionPathError, OSError):
            return [], "0"
        # Silently auto-merge unambiguous miRNA / exact canonical duplicates left in older cached graphs.
        from netmedex.node_merge import merge_duplicate_nodes

        work = G.copy()
        stats = merge_duplicate_nodes(work, concepts_only=True)
        if stats.get("nodes_removed", 0) > 0:
            with open(graph_path, "wb") as fp:
                pickle.dump(work, fp)
            G = work
        return _render_duplicate_candidates(G)

    @app.callback(
        Output("possible-duplicates-status", "children"),
        Output("cy", "elements", allow_duplicate=True),
        Input({"type": "merge-duplicate-btn", "pair": ALL}, "n_clicks"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def merge_selected_duplicate(clicks, session_data):
        if not clicks or not any(clicks):
            return no_update, no_update
        trig = callback_context.triggered_id
        if not isinstance(trig, dict) or "pair" not in trig:
            return no_update, no_update
        from netmedex.node_merge import merge_into

        pair = json.loads(trig["pair"])
        keep, drop = pair["keep"], pair["drop"]
        try:
            graph_path = resolve_session_savepath(session_data)["graph"]
            G = load_graph_cached(graph_path).copy()
        except (SessionPathError, OSError):
            return "Graph unavailable.", no_update
        if keep not in G or drop not in G:
            return "Pair already updated.", no_update
        keep_name = str(G.nodes[keep].get("name") or keep)
        drop_name = str(G.nodes[drop].get("name") or drop)
        merge_into(G, keep, drop, reason="user:manual")
        with open(graph_path, "wb") as fp:
            pickle.dump(G, fp)
        graph_json = create_cytoscape_js(G, style="dash")
        elements = graph_json["elements"]["nodes"] + graph_json["elements"]["edges"]
        return f"Merged '{drop_name}' into '{keep_name}'.", elements

