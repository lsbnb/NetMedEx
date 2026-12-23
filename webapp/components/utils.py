from __future__ import annotations

import dash
from dash import html


def generate_param_title(title, descriptions, is_right=False, id=None):
    class_name = "info-outer info-right" if is_right else "info-outer info-left"
    span_props = {
        "className": class_name,
        "data-tooltip": descriptions,
        "data-x": "0px",
        "data-y": "0px",
    }

    # Handle optional ID for H5 and Span
    h5_props = {"children": title}
    if id:
        h5_props["id"] = id
        span_props["id"] = f"{id}-tooltip"

    return html.Div(
        [
            html.H5(**h5_props),
            html.Span(
                [
                    html.Img(src=dash.get_asset_url("icon_info.svg"), className="info-img"),
                ],
                **span_props,
            ),
        ],
        className="param-title",
    )


def icon_download():
    return html.Img(
        src=dash.get_asset_url("icon_download.svg"),
        width=20,
        height=20,
        style={"margin-right": "5px"},
    )


def icon_search():
    return html.Img(
        src=dash.get_asset_url("icon_search.svg"),
        width=20,
        height=20,
        style={"margin-right": "5px"},
    )


def icon_graph():
    return html.Img(
        src=dash.get_asset_url("icon_graph.svg"),
        width=20,
        height=20,
        style={"margin-right": "5px"},
    )


def icon_chat():
    return html.Img(
        src=dash.get_asset_url("icon_chat.svg"),
        width=20,
        height=20,
        style={"margin-right": "5px"},
    )


def collapsible_section(section_id, icon, title, hint, children, is_open=False, **kwargs):
    """One collapsible sidebar block (Search, Graph and Chat tabs share it).

    Open/closed state is remembered per browser by clientside_scripts_v10.js
    (netmedexInitGraphSections), keyed on the element id."""
    return html.Details(
        [
            html.Summary(
                [
                    html.I(className=f"bi {icon} graph-section-icon"),
                    html.Span(title, className="graph-section-title"),
                    html.Span(hint, className="graph-section-hint"),
                    html.I(className="bi bi-chevron-down graph-section-chevron"),
                ],
                className="graph-section-summary",
            ),
            html.Div(children, className="graph-section-body"),
        ],
        id=section_id,
        open=is_open,
        className="graph-section",
        **kwargs,
    )


def stat_chip(icon, stat_id, label, initial="0"):
    """Compact "icon value label" counter used by the sidebar stats bars."""
    return html.Div(
        [
            html.I(className=f"bi {icon} me-1"),
            html.Span(initial, id=stat_id, className="fw-bold"),
            html.Span(label, className="graph-stat-label"),
        ],
        className="graph-stat",
    )


def nexia_surf():
    """An interactive wave shared by literature search and chat progress."""
    return html.Button(
        [
            html.Span(className="nexia-ocean-layer back"),
            html.Span(className="nexia-ocean-layer mid"),
            html.Span(className="nexia-ocean-layer front"),
            html.Span([
                html.Canvas(width=228, height=162),
                html.Span(className="nexia-pet"),
                html.Span(className="nexia-board"),
                html.Span(className="nexia-spray"),
            ], className="nexia-rider", **{"aria-hidden": "true"}),
        ],
        type="button",
        className="nexia-ocean-wave",
        title="Make NEXIA jump",
        **{"aria-label": "Make NEXIA jump on the wave"},
    )
