"""Exploratory review stays separate from the main answer and graph."""
import dash_bootstrap_components as dbc
from dash import dcc, html

from netmedex.discovery import pubmed_url, screen_summary
from webapp.components.utils import nexia_surf

discovery = dbc.Button(
    [html.I(className="bi bi-compass me-2"), html.Span("Discover hypotheses"),
     html.I(className="bi bi-box-arrow-up-right ms-auto", **{"aria-hidden": "true"})],
    id="discovery-open", size="sm", className="w-100 mt-2 discovery-open-btn",
    title="Open the hypothesis review panel in NEXIA",
)

discovery_panel = html.Div([
    dcc.Store(id="discovery-request"),
    dcc.Store(id="discovery-preview"),
    dcc.Store(id="discovery-ack"),
    html.Button("Show Discovery controls", id="discovery-reopen", type="button"),
    html.Div(id="discovery-source", className="small"),
    dcc.Dropdown(id="discovery-path", clearable=False, searchable=False,
                 placeholder="Select a path in Path Finder"),
    html.Div(id="discovery-count", className="small", role="status"),
    html.Details([
        html.Summary("Evidence & literature checks"),
        html.Div(["Reviewing evidence…", nexia_surf()], id="discovery-progress", role="status", hidden=True),
        html.Div(id="discovery-review"),
    ], id="discovery-details", open=True),
    html.Div([
        dbc.Button("Ask NEXIA", id="discovery-ask", size="sm", title="Send this hypothesis for interpretation"),
        dbc.Button("Check PubMed", id="discovery-check", size="sm", outline=True, color="primary"),
        dbc.Button("Report", id="discovery-report", size="sm", outline=True, color="secondary",
                   title="Download the NEXIA research report including Discovery reviews"),
    ], id="discovery-actions"),
], id="discovery-panel")


def _links(ids):
    return [html.A(f"PMID {pid}", href=f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                   target="_blank", rel="noopener noreferrer", className="me-2")
            if pid.isdecimal() else html.Span(pid, className="me-2") for pid in ids]


def _article(item):
    return html.Details([
        html.Summary(f"PMID {item['pmid']} · {item['title']}"),
        html.Div(_links([item["pmid"]])),
        html.Blockquote(item["excerpt"] or "No single sentence matched the literal terms and any required cue.",
                        className="border-start ps-2 my-1"),
    ], className="mt-2")


def review_panel(data, screen, language="English"):
    followups = {
        "Traditional Chinese": ("哪個步驟的證據最薄弱？", "本次研究中的文獻是否有反駁這條路徑的證據？"),
        "Japanese": ("どの段階の根拠が最も弱いですか？", "この経路に反する論文はありますか？"),
        "Korean": ("어떤 단계의 근거가 가장 약한가요?", "이 경로에 반하는 논문이 있나요?"),
        "Spanish": ("¿Qué paso tiene menos respaldo?", "¿Hay estudios que contradigan esta ruta?"),
        "French": ("Quelle étape est la moins étayée ?", "Des études contredisent-elles ce chemin ?"),
    }.get(language, ("Which step has the weakest evidence?", "Do any session papers contradict this path?"))
    rows = []
    for i, step in enumerate(data["steps"]):
        detail = [html.Div(_links(step["papers"]))]
        if step["null"]:
            detail.append(html.Div(["No effect · ", *_links(step["null"])]))
        for q in step["quotes"]:
            detail.append(html.Div([
                html.Strong(f"{q['direction']} · {q['relation']} "), *_links([q["pmid"]]),
                html.Blockquote(q["text"], className="border-start ps-2 my-1")
                if q.get("exact") else html.P([
                    html.Strong("Verify wording · " if q.get("exact") is False else "Source unavailable · "),
                    q["text"],
                ], className="my-1"),
            ]))
        rows.append(html.Tr([
            html.Td([html.Button(step["pair"], type="button", className="discovery-step",
                                 **{"data-step": str(i)}, title="Focus this edge on the network"),
                     html.Div("Review first", className="fw-bold text-primary")
                     if i == data["weakest"] else None]),
            html.Td([html.Div(f) for f in step["flags"]] or "Forward quote available"),
            html.Td(html.Details([
                html.Summary(f"{len(step['aligned'])}/{len(step['papers'])} papers"), *detail,
            ]) if step["papers"] or step["quotes"] else "None"),
        ]))
    checks = []
    for label, term in data["queries"].items():
        result = screen["results"][label] if screen else None
        checks.append(html.Div([
            html.A(label + " ↗", href=pubmed_url(term), target="_blank", rel="noopener noreferrer",
                   className="fw-semibold"),
            html.Div("All path terms in a title or abstract." if label == "Novelty check"
                     else "Null or opposing language for the step marked Review first."),
            html.Details([html.Summary("Preview query"), html.Code(term)]),
            html.Div(screen_summary(result), className="mt-1 fw-semibold") if result else None,
            *([_article(item) for item in result.get("articles", [])] if result else []),
            *(_links([pid for pid in result.get("pmids", []) if pid not in
                      {a["pmid"] for a in result.get("articles", [])}]) if result else []),
        ], className="col-12"))
    return html.Div([
        html.Div([
            html.Small(data["tier"], className="fw-semibold text-primary"),
            html.H6(data["hypothesis"], className="mt-1 mb-1"),
            html.Div("Candidate only. Arrows follow path order and do not imply causation."),
        ], className="border rounded bg-light p-2 my-2"),
        html.Dl([html.Div([html.Dt(key), html.Dd(value, className="mb-2")])
                 for key, value in data["summary"].items()]),
        html.Details([
            html.Summary("How automatic recommendations are ranked"),
            html.P("Check conflicts, species mismatches and review-only evidence first. "
                   "Ranking favors quoted steps and question matches. For unquoted endpoint pairs, "
                   "paper support and less connected intermediates take precedence. Other signals include separate papers and unlinked endpoints. "
                   "One route per intermediate. Priority guides reading, not proof of novelty."),
        ], className="mb-2"),
        html.H6("Evidence gaps and conflicts"),
        dbc.Table([html.Thead(html.Tr([html.Th(s) for s in
                   ("Step", "Evidence", "Quoted / linked")])), html.Tbody(rows)],
                  size="sm", responsive=True, className="mb-2"),
        html.Div(["Shared forward-quote PMIDs · ", *(_links(data["common"]) or ["None"])]),
        html.P("Counts show forward-quoted papers / linked papers. Compare species, tissue, "
               "intervention and outcome across studies. Shared papers alone do not establish mediation."),
        html.H6("Questions for NEXIA"),
        html.Div([html.Button(prompt, type="button", className="discovery-followup") for prompt in followups], className="mb-2"),
        html.H6("Independent literature check", className="border-top pt-3"),
        html.Div(checks, className="row gy-2"),
        html.Div("Checked " + screen["checked"] if screen else
                 "Not run. Check PubMed sends the two queries above to NCBI. Session PMIDs are filtered locally.",
                 className="mt-2 text-muted"),
        html.Div("Up to 100 records per query. Matches require review. "
                 "No hits do not establish novelty.", className="text-muted"),
    ], className="small text-break")
