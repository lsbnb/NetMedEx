"""NEXIA Discovery. A single reviewed path is separate from the user's canvas selection."""
import json
from itertools import pairwise

from dash import Input, Output, State, ctx, html
from dash.exceptions import PreventUpdate

from netmedex.discovery import candidates, labels, review, screen_pubmed
from netmedex.question_focus import question_texts
from webapp.callbacks.graph_utils import load_graph_cached
from webapp.callbacks.node_connect import _extract_shown_positions, build_path_elements
from webapp.chat_language import research_language
from webapp.chat_scope import read_chat_scope
from webapp.components.discovery import review_panel
from webapp.research_report import discovery_records, save_discovery
from webapp.utils import SessionPathError, resolve_session_savepath


def preview(graph, path, elements):
    base = [el for el in elements or [] if not el["data"].get("discovery_temp")]
    shown = {str(d["raw_node_id"]): d["id"] for el in base
             if "raw_node_id" in (d := el["data"])}
    raw = {v: k for k, v in shown.items()}
    pairs = {frozenset((raw.get(d["source"]), raw.get(d["target"])))
             for el in base if "source" in (d := el["data"])}
    extra, _ = build_path_elements(graph, {0: path}, shown, pairs, _extract_shown_positions(base))
    for el in extra:
        d = el["data"]
        d["discovery_temp"] = True
        if "raw_node_id" in d:
            shown[str(d["raw_node_id"])] = d["id"]
    return dict(extra=extra, highlight=dict(raw=list(map(str, path)), names=labels(graph, path),
                path=[shown[str(n)] for n in path], source="discovery", keep_context=False))


def discovery_view(selection):
    """Do not copy other spotlights, inferred edges, external papers or snapshots."""
    try:
        ids = json.loads(selection)
    except (TypeError, ValueError):
        return None
    if not isinstance(ids, list) or not 2 <= len(ids) <= 16 or not all(isinstance(n, str) and n for n in ids):
        return None
    return dict(discovery=True, visible=ids, spotlight=ids, selected=[],
                selected_paths=[dict(raw=ids, source="discovery")],
                active_edge_pairs=[list(pair) for pair in pairwise(ids)])


def build_ask_question(data, route, language):
    if language == "Traditional Chinese":
        return (
            f"請檢視候選假說：{data['question']}\n候選路徑：{route}\n"
            "請逐步核對本次研究的文獻摘要，列出 PMID，區分共同提及與直接證據，"
            "指出相互矛盾或缺少的證據，並避免預設中介關係成立。"
        )
    if language == "Japanese":
        return (
            f"候補仮説を検証してください：{data['question']}\n"
            f"選択された経路：{route}\n"
            "各段階を本セッションの文献抄録と照合し、PMID を明記してください。"
            "単なる共起と直接的な証拠を区別し、矛盾や不足している根拠を指摘してください。"
            "媒介関係を前提としないでください。"
        )
    prompt = (
        f"Explore this hypothesis: {data['question']}\nSelected path: {route}. "
        "Check each step against session abstracts. Cite PMIDs, distinguish co-mentions "
        "from direct evidence, and identify conflicts and gaps. Do not assume mediation."
    )
    if language and language != "English":
        prompt += f" Answer in {language}."
    return prompt


def callbacks(app):
    app.clientside_callback(
        """function(clicks) {
            if (!clicks) return window.dash_clientside.no_update;
            const restore = document.getElementById("chat-edge-restore-btn");
            if (restore && restore.offsetWidth) restore.click();
            return "discovery";
        }""",
        Output("chat-use-graph-network", "value", allow_duplicate=True),
        Input("discovery-open", "n_clicks"), prevent_initial_call=True,
    )
    app.clientside_callback(
        """function(...args) {return window.netmedexDiscovery(...args)}""",
        Output("discovery-ack", "data"),
        Input("chat-use-graph-network", "value"), Input("discovery-preview", "data"),
        Input("twohop-highlight-paths", "data"), Input("current-session-path", "data"),
        State("cy", "elements"), State("discovery-path", "value"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("discovery-source", "children"), Output("discovery-path", "options"),
        Output("discovery-path", "value"),
        Input("discovery-request", "data"), State("current-session-path", "data"),
        State("cy", "elements"), prevent_initial_call=True,
    )
    def open_review(request, session, elements):
        if not request or request["session"] != session:
            return "", [], None
        try:
            graph = load_graph_cached(resolve_session_savepath(session)["graph"])
        except (SessionPathError, OSError):
            return "Build a network to explore hypotheses.", [], None
        selected = request["paths"]
        paths = candidates(graph, selected, elements)
        if not paths:
            return "No matching route. Select endpoints in Path Finder or highlight a path.", [], None
        query = next(iter(question_texts(graph.graph)), graph.graph.get("question", ""))
        language = research_language(query, graph.graph.get("language"))
        if language == "Japanese":
            source = "強調表示された経路" if selected else "推奨仮説"
            source_line = f"{source} · {len(paths)} 件 · 1 件を表示中"
        elif language == "Traditional Chinese":
            source = "已標記路徑" if selected else "排序候選假說"
            source_line = f"{source} · 共 {len(paths)} 條 · 檢視其中 1 條"
        else:
            source = "Highlighted paths" if selected else "Ranked hypotheses"
            source_line = f"{source} · {len(paths)} available · reviewing one"
        options = [dict(label=f"{i}. " + " → ".join(labels(graph, path)),
                        value=json.dumps(list(map(str, path))))
                   for i, path in enumerate(paths, 1)]
        return source_line, options, options[0]["value"]

    @app.callback(
        Output("discovery-review", "children"), Output("discovery-count", "children"),
        Output("discovery-preview", "data"), Output("discovery-details", "open"),
        Input("discovery-path", "value"), Input("discovery-check", "n_clicks"),
        State("current-session-path", "data"), State("discovery-request", "data"),
        State("cy", "elements"),
        running=[(Output("discovery-check", "disabled"), True, False),
                 (Output("discovery-path", "disabled"), True, False),
                 (Output("discovery-progress", "hidden"), False, True),
                 (Output("discovery-ask", "disabled"), True, False)],
        prevent_initial_call=True,
    )
    def inspect_path(selection, _, session, request, elements):
        if not selection or not request or request["session"] != session:
            return "", "", None, False
        try:
            location = resolve_session_savepath(session)["graph"]
            graph = load_graph_cached(location)
            revision = read_chat_scope(location).get("revision")
            paths = candidates(graph, request["paths"], elements)
            ids = json.loads(selection)
            path = next(p for p in paths if list(map(str, p)) == ids)
            query = next(iter(question_texts(graph.graph)), graph.graph.get("question", ""))
            language = research_language(query, graph.graph.get("language"))
            data = review(graph, path, language=language)
        except (SessionPathError, OSError, ValueError, StopIteration, TypeError):
            return "Network changed. Select a path again.", "Selection expired", None, True
        check = ctx.triggered_id == "discovery-check"
        screen = screen_pubmed(graph, data["queries"]) if check else None
        edges = len(ids) - 1
        hits = {pid for result in screen["results"].values() for pid in result.get("pmids", [])} if screen else set()
        if language == "Japanese":
            counts = f"1 経路 · {len(ids)} ノード · {edges} エッジ"
            if screen:
                counts += f" · 外部文献 {len(hits)} 件を表示" if hits else " · PubMed 結果を確認"
            else:
                counts += " · PubMed 未確認"
        elif language == "Traditional Chinese":
            counts = f"1 條路徑 · {len(ids)} 個節點 · {edges} 條邊"
            if screen:
                counts += f" · 顯示 {len(hits)} 篇外部線索" if hits else " · 請檢視 PubMed 結果"
            else:
                counts += " · 尚未檢索 PubMed"
        else:
            counts = f"1 path · {len(ids)} nodes · {edges} edge" + ("s" if edges > 1 else "")
            if screen:
                counts += f" · {len(hits)} external leads shown" if hits else " · See PubMed results"
            else:
                counts += " · PubMed not checked"
        save_discovery(location, data, screen, revision)
        result = dict(session=session, key=request["key"], selection=selection,
                      question=data["hypothesis"], language=language, checked=check,
                      warning=any(s["flags"] for s in data["steps"]), **preview(graph, path, elements))
        return review_panel(data, screen, language), counts, result, True

    @app.callback(
        Output("suggested-question-store", "data", allow_duplicate=True),
        Input("discovery-ask", "n_clicks"), State("discovery-preview", "data"),
        State("discovery-path", "value"), State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def ask(clicks, data, selection, session):
        if not clicks or not data or data["selection"] != selection or data["session"] != session:
            raise PreventUpdate
        route = " → ".join(data["highlight"]["names"])
        language = data.get("language") or "English"
        return dict(token=session, language=language,
                    question=build_ask_question(data, route, language))

    @app.callback(
        Output("discovery-history", "children"), Output("discovery-total", "children"),
        Input("current-session-path", "data"), Input("discovery-preview", "data"),
        Input("nexia-history-refresh", "data"),
    )
    def history(session, _review, _refresh):
        if not session:
            return [], ""
        try:
            rows = discovery_records(resolve_session_savepath(session)["graph"])
        except SessionPathError:
            return [], ""
        count = f" · {len(rows)} review" + ("s" if len(rows) != 1 else "") if rows else ""
        return [html.Details([html.Summary(r["title"]), html.Pre(r["text"])],
                             className="nexia-round") for r in reversed(rows)], count
