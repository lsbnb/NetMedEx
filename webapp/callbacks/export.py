import logging
import os

from dash import Input, Output, State, dcc, no_update

from netmedex.cytoscape_js import save_as_html
from netmedex.cytoscape_xgmml import save_as_xgmml
from webapp.callbacks.graph_utils import rebuild_graph
from webapp.utils import SessionPathError, resolve_session_savepath

logger = logging.getLogger(__name__)


def _resolve_savepath(session_data):
    try:
        return resolve_session_savepath(session_data)
    except SessionPathError:
        return None


def _safe_download_name(name: str, fallback: str) -> str:
    safe = "".join(c if c.isalnum() or c in ("-", "_", ".") else "_" for c in str(name))
    safe = safe.strip("._")
    return safe or fallback


def callbacks(app):
    # A graph loaded from a .pkl file has no PubTator/BioC data next to it; the
    # button did nothing then. It is disabled and says why instead.
    @app.callback(
        Output("download-pubtator-btn", "disabled"),
        Output("download-pubtator-btn", "title"),
        Input("current-session-path", "data"),
        Input("cy", "elements"),
    )
    def pubtator_available(session_data, _elements):
        import os

        savepath = _resolve_savepath(session_data) if session_data else None
        if savepath is None:
            return True, "Build or load a network first."
        for key in ("biocjson", "pubtator"):
            path = savepath.get(key, "")
            if path and os.path.exists(path):
                return False, "Download the annotated articles of this network (BioC-JSON or PubTator)."
        return True, (
            "Not available: this network was loaded from a .pkl file, which does not include "
            "the PubTator article data. Use the .pkl export or rebuild the network from a search."
        )

    @app.callback(
        Output("download-pubtator", "data"),
        Input("download-pubtator-btn", "n_clicks"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def download_pubtator(n_clicks, session_data):
        savepath = _resolve_savepath(session_data)
        if savepath is None:
            return

        import os

        # Prefer BioC-JSON (preserves journal/date/authors) over plain pubtator format
        biocjson_path = savepath.get("biocjson", "")
        if biocjson_path and os.path.exists(biocjson_path):
            return dcc.send_file(biocjson_path, filename="output.biocjson")

        if not os.path.exists(savepath["pubtator"]):
            return None  # Silent failure or add alert if possible

        return dcc.send_file(savepath["pubtator"], filename="output.pubtator")

    @app.callback(
        Output("export-html", "data"),
        Input("export-btn-html", "n_clicks"),
        State("graph-layout", "value"),
        State("node-degree", "value"),
        State("graph-cut-weight", "value"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def export_html(n_clicks, layout, node_degree, weight, session_data):
        try:
            savepath = _resolve_savepath(session_data)
            if savepath is None:
                return no_update

            if not os.path.exists(savepath.get("graph", "")):
                return no_update

            G = rebuild_graph(
                node_degree, weight, format="html", with_layout=True, graph_path=savepath["graph"]
            )
            save_as_html(G, savepath["html"], layout=layout)
            return dcc.send_file(savepath["html"], filename="output.html")
        except Exception as e:
            logger.error("Failed to export HTML: %s", e, exc_info=True)
            return no_update

    @app.callback(
        Output("export-xgmml", "data"),
        Input("export-btn-xgmml", "n_clicks"),
        State("graph-layout", "value"),
        State("node-degree", "value"),
        State("graph-cut-weight", "value"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def export_xgmml(n_clicks, layout, node_degree, weight, session_data):
        try:
            savepath = _resolve_savepath(session_data)
            if savepath is None:
                return no_update

            if not os.path.exists(savepath.get("graph", "")):
                return no_update

            G = rebuild_graph(
                node_degree, weight, format="xgmml", with_layout=True, graph_path=savepath["graph"]
            )
            save_as_xgmml(G, savepath["xgmml"])
            return dcc.send_file(savepath["xgmml"], filename="output.xgmml")
        except Exception as e:
            logger.error("Failed to export XGMML: %s", e, exc_info=True)
            return no_update

    @app.callback(
        Output("export-edge-csv", "data"),
        Input("export-edge-btn", "n_clicks"),
        State("cy", "tapEdgeData"),
        State("pmid-title-dict", "data"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def export_edge_csv(n_clicks, tap_edge, pmid_title, session_data):
        import csv

        try:
            savepath = _resolve_savepath(session_data)
            if savepath is None or not tap_edge or not pmid_title:
                return no_update

            with open(savepath["edge_info"], "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["PMID", "Title"])
                writer.writerows([[pmid, pmid_title.get(pmid, "")] for pmid in tap_edge.get("pmids", [])])
            label_text = tap_edge.get("label", "edge")
            parts = label_text.split(" (interacts with) ") if " (interacts with) " in label_text else [label_text]
            n1 = parts[0]
            n2 = parts[1] if len(parts) > 1 else "data"
            filename = _safe_download_name(f"{n1}_{n2}.csv", "edge_info.csv")
            return dcc.send_file(savepath["edge_info"], filename=filename)
        except Exception as e:
            logger.error("Failed to export edge CSV: %s", e, exc_info=True)
            return no_update

    @app.callback(
        Output("export-graph", "data"),
        Input("export-btn-graph", "n_clicks"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def export_graph_pickle(n_clicks, session_data):
        """Export the full graph state as a pickle file."""
        try:
            savepath = _resolve_savepath(session_data)
            if savepath is None or not savepath.get("graph") or not os.path.exists(savepath["graph"]):
                return no_update

            return dcc.send_file(savepath["graph"], filename="netmedex_graph.pkl")
        except Exception as e:
            logger.error("Failed to export graph pickle: %s", e, exc_info=True)
            return no_update

    @app.callback(
        Output("export-ris", "data"),
        Input("export-btn-ris", "n_clicks"),
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def export_ris(n_clicks, session_data):
        """Export bibliography of articles in the graph in RIS format."""
        from netmedex.graph import load_graph
        from netmedex.pubtator_data import PubTatorArticle
        from netmedex.pubtator_parser import PubTatorIO
        from netmedex.ris_exporter import convert_to_ris

        try:
            savepath = _resolve_savepath(session_data)
            if savepath is None or not savepath.get("graph"):
                return no_update

            G = load_graph(savepath["graph"])
            pmid_metadata = G.graph.get("pmid_metadata", {})
            pmid_title = G.graph.get("pmid_title", {})
            bioc_meta = {}

            # Enrich RIS fields from original BioC-JSON when graph metadata is incomplete.
            biocjson_path = savepath.get("biocjson", "")
            if biocjson_path and os.path.exists(biocjson_path):
                collection = PubTatorIO.parse(biocjson_path)
                for article in collection.articles:
                    bioc_meta[str(article.pmid)] = {
                        "journal": article.journal,
                        "date": article.date,
                        "doi": article.doi,
                        "volume": article.volume,
                        "issue": article.issue,
                        "pages": article.pages,
                        "authors": (article.metadata or {}).get("authors"),
                    }

            articles = []
            # Use pmid_title to ensure we only export PMIDs that have a title in the graph
            for pmid, title in pmid_title.items():
                meta = pmid_metadata.get(str(pmid), {})
                fallback = bioc_meta.get(str(pmid), {})
                authors = meta.get("authors") or fallback.get("authors")
                citation_count = meta.get("citation_count")
                articles.append(
                    PubTatorArticle(
                        pmid=pmid,
                        title=title,
                        journal=meta.get("journal") or fallback.get("journal"),
                        date=meta.get("date") or fallback.get("date"),
                        doi=meta.get("doi") or fallback.get("doi"),
                        volume=meta.get("volume") or fallback.get("volume"),
                        issue=meta.get("issue") or fallback.get("issue"),
                        pages=meta.get("pages") or fallback.get("pages"),
                        abstract=None,
                        annotations=[],
                        relations=[],
                        metadata={
                            "authors": authors,
                            "citation_count": citation_count,
                        },
                    )
                )

            if not articles:
                return no_update

            ris_content = convert_to_ris(articles)
            with open(savepath["ris"], "w") as f:
                f.write(ris_content)

            return dcc.send_file(savepath["ris"], filename="citations.ris")
        except Exception as e:
            logger.error("Failed to export RIS: %s", e, exc_info=True)
            return no_update
