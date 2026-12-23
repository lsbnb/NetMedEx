"""Exploratory review stays separate from the main answer and graph."""
import dash_bootstrap_components as dbc
from dash import dcc, html

from netmedex.discovery import pubmed_url, screen_summary
from webapp.components.utils import nexia_surf

discovery = dbc.Button(
    [html.I(className="bi bi-compass me-2"), html.Span("Review in Discovery"),
     html.I(className="bi bi-box-arrow-up-right ms-auto", **{"aria-hidden": "true"})],
    id="discovery-open", size="sm", className="w-100 mt-2 discovery-open-btn",
    title="Send these paths to the Discovery tab in NEXIA",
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
        dbc.Button("Ask NEXIA about this path", id="discovery-ask", size="sm", title="Send this hypothesis for interpretation"),
        dbc.Button("Check PubMed", id="discovery-check", size="sm", outline=True, color="primary"),
    ], id="discovery-actions"),
], id="discovery-panel")


def _links(ids):
    return [html.A(f"PMID {pid}", href=f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                   target="_blank", rel="noopener noreferrer", className="me-2")
            if pid.isdecimal() else html.Span(pid, className="me-2") for pid in ids]


_UI_TEXT = {
    "English": {
        "disclaimer": "Candidate only. Arrows follow path order and do not imply causation.",
        "rank_summary": "How automatic recommendations are ranked",
        "rank_body": (
            "Check conflicts, species mismatches and review-only evidence first. "
            "Ranking favors quoted steps and question matches. For unquoted endpoint pairs, "
            "paper support and less connected intermediates take precedence. Other signals include separate papers and unlinked endpoints. "
            "One route per intermediate. Priority guides reading, not proof of novelty."
        ),
        "gaps_title": "Evidence gaps and conflicts",
        "th_step": "Step",
        "th_evidence": "Evidence",
        "th_quoted": "Quoted / linked",
        "focus_edge": "Focus this edge on the network",
        "review_first": "Review first",
        "forward_ok": "Forward quote available",
        "papers": "papers",
        "none": "None",
        "no_effect": "No effect · ",
        "verify_wording": "Verify wording · ",
        "source_unavail": "Source unavailable · ",
        "dir_forward": "Forward",
        "dir_reverse": "Reverse",
        "shared_pmids": "Shared forward-quote PMIDs · ",
        "counts_note": (
            "Counts show forward-quoted papers / linked papers. Compare species, tissue, "
            "intervention and outcome across studies. Shared papers alone do not establish mediation."
        ),
        "questions_title": "Questions for NEXIA",
        "check_title": "Independent literature check",
        "novelty_label": "Novelty check",
        "counter_label": "Counter-evidence search",
        "novelty_desc": "All path terms in a title or abstract.",
        "counter_desc": "Null or opposing language for the step marked Review first.",
        "preview_query": "Preview query",
        "checked_prefix": "Checked ",
        "not_run": "Not run. Check PubMed sends the two queries above to NCBI. Session PMIDs are filtered locally.",
        "screen_note": "Up to 100 records per query. Matches require review. No hits do not establish novelty.",
        "no_excerpt": "No single sentence matched the literal terms and any required cue.",
    },
    "Traditional Chinese": {
        "disclaimer": "僅供參考假說。箭頭依路徑順序顯示，並不代表因果關係。",
        "rank_summary": "自動推薦排序原則",
        "rank_body": (
            "系統優先提示存在衝突、物種不一致與僅綜述文獻的步驟；"
            "排序偏好具引句與符合問題的步驟；若兩端缺乏引句，則優先考慮文獻支持度與連接度較低的中介節點。"
            "其他訊號包含跨文獻分離與兩端未直連；每個中介節點僅保留一條代表路徑。"
            "排序用於引導閱讀，並非新穎性證明。"
        ),
        "gaps_title": "證據缺口與衝突",
        "th_step": "步驟",
        "th_evidence": "證據狀態",
        "th_quoted": "引句 / 關聯文獻",
        "focus_edge": "在圖譜中聚焦此邊",
        "review_first": "優先核對",
        "forward_ok": "具方向一致的引句",
        "papers": "篇文獻",
        "none": "無",
        "no_effect": "無效果 · ",
        "verify_wording": "請核對用詞 · ",
        "source_unavail": "無法取得原文 · ",
        "dir_forward": "正向",
        "dir_reverse": "反向",
        "shared_pmids": "共同正向引句 PMID · ",
        "counts_note": (
            "計數代表「具正向引句文獻 / 關聯文獻」。跨研究比對時請核對物種、組織、"
            "干預方式與結果指標；單靠共同文獻無法確立中介關係。"
        ),
        "questions_title": "詢問 NEXIA",
        "check_title": "獨立文獻檢核",
        "novelty_label": "新穎性檢索",
        "counter_label": "反證檢索",
        "novelty_desc": "標題或摘要同時出現所有路徑詞彙。",
        "counter_desc": "針對標記為「優先核對」的步驟檢索無效果或相反結論。",
        "preview_query": "預覽檢索式",
        "checked_prefix": "檢索時間 ",
        "not_run": "尚未執行。點擊 Check PubMed 會將上方兩組檢索式送至 NCBI，本次圖譜的 PMID 將於本地過濾。",
        "screen_note": "每組檢索最多檢查 100 篇；命中結果仍需人工核對，無命中不代表具新穎性。",
        "no_excerpt": "未找到同時符合所有關鍵字與條件詞的單一句子。",
    },
    "Japanese": {
        "disclaimer": "候補仮説のみ。矢印は経路の順序を示し、因果関係を意味しません。",
        "rank_summary": "自動推奨のランキング基準",
        "rank_body": (
            "矛盾・生物種の不一致・総説論文のみの根拠を優先的に確認します。"
            "ランキングは引用文付きの段階と質問への適合度を重視します。"
            "引用文のない端点ペアでは文献数と接続度の低い媒介ノードを優先します。"
            "各媒介ノードにつき 1 経路を表示します。優先度は閲覧の目安であり新規性の証明ではありません。"
        ),
        "gaps_title": "エビデンスのギャップと矛盾",
        "th_step": "段階",
        "th_evidence": "エビデンス",
        "th_quoted": "引用 / 関連文献",
        "focus_edge": "グラフでこのエッジを強調",
        "review_first": "優先確認",
        "forward_ok": "順方向の引用文あり",
        "papers": "件の文献",
        "none": "なし",
        "no_effect": "効果なし · ",
        "verify_wording": "表現を要確認 · ",
        "source_unavail": "原文取得不可 · ",
        "dir_forward": "順方向",
        "dir_reverse": "逆方向",
        "shared_pmids": "共通の順方向引用 PMID · ",
        "counts_note": (
            "数値は「順方向引用文献 / 関連文献」を示します。研究間で生物種・組織・"
            "介入条件・評価指標を比較してください。共通文献のみでは媒介関係は証明できません。"
        ),
        "questions_title": "NEXIA への質問候補",
        "check_title": "独立した文献チェック",
        "novelty_label": "新規性チェック",
        "counter_label": "反証検索",
        "novelty_desc": "タイトルまたは抄録にすべての経路語を含む文献。",
        "counter_desc": "「優先確認」の段階に対する効果なし・反対表現の検索。",
        "preview_query": "検索式を表示",
        "checked_prefix": "検索日時 ",
        "not_run": "未実行。Check PubMed は上記 2 件の検索式を NCBI に送信します（セッション内 PMID はローカルで除外）。",
        "screen_note": "各検索式で最大 100 件まで確認します。一致結果は要精査で、0 件でも新規性は証明されません。",
        "no_excerpt": "指定された全語句と条件表現を含む単一文は見つかりませんでした。",
    },
}


def _ui(language):
    return _UI_TEXT.get(language, _UI_TEXT["English"])


def _article(item, ui=None):
    ui = ui or _UI_TEXT["English"]
    return html.Details([
        html.Summary(f"PMID {item['pmid']} · {item['title']}"),
        html.Div(_links([item["pmid"]])),
        html.Blockquote(item["excerpt"] or ui["no_excerpt"],
                        className="border-start ps-2 my-1"),
    ], className="mt-2")


def review_panel(data, screen, language="English"):
    ui = _ui(language)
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
            detail.append(html.Div([ui["no_effect"], *_links(step["null"])]))
        for q in step["quotes"]:
            dir_label = ui["dir_forward"] if q["direction"] == "Forward" else ui["dir_reverse"]
            detail.append(html.Div([
                html.Strong(f"{dir_label} · {q['relation']} "), *_links([q["pmid"]]),
                html.Blockquote(q["text"], className="border-start ps-2 my-1")
                if q.get("exact") else html.P([
                    html.Strong(ui["verify_wording"] if q.get("exact") is False else ui["source_unavail"]),
                    q["text"],
                ], className="my-1"),
            ]))
        rows.append(html.Tr([
            html.Td([html.Button(step["pair"], type="button", className="discovery-step",
                                 **{"data-step": str(i)}, title=ui["focus_edge"]),
                     html.Div(ui["review_first"], className="fw-bold text-primary")
                     if i == data["weakest"] else None]),
            html.Td([html.Div(f) for f in step["flags"]] or ui["forward_ok"]),
            html.Td(html.Details([
                html.Summary(f"{len(step['aligned'])}/{len(step['papers'])} {ui['papers']}"), *detail,
            ]) if step["papers"] or step["quotes"] else ui["none"]),
        ]))
    checks = []
    for label, term in data["queries"].items():
        result = screen["results"][label] if screen else None
        display_label = ui["novelty_label"] if label == "Novelty check" else ui["counter_label"]
        display_desc = ui["novelty_desc"] if label == "Novelty check" else ui["counter_desc"]
        checks.append(html.Div([
            html.A(display_label + " ↗", href=pubmed_url(term), target="_blank", rel="noopener noreferrer",
                   className="fw-semibold"),
            html.Div(display_desc),
            html.Details([html.Summary(ui["preview_query"]), html.Code(term)]),
            html.Div(screen_summary(result), className="mt-1 fw-semibold") if result else None,
            *([_article(item, ui) for item in result.get("articles", [])] if result else []),
            *(_links([pid for pid in result.get("pmids", []) if pid not in
                      {a["pmid"] for a in result.get("articles", [])}]) if result else []),
        ], className="discovery-check-item"))
    return html.Div([
        html.Div([
            html.Small(data["tier"], className="fw-semibold text-primary"),
            html.H6(data["hypothesis"], className="mt-1 mb-1"),
            html.Div(ui["disclaimer"]),
        ], className="border rounded bg-light p-2 my-2"),
        html.Dl([html.Div([html.Dt(key), html.Dd(value, className="mb-2")])
                 for key, value in data["summary"].items()]),
        html.Details([
            html.Summary(ui["rank_summary"]),
            html.P(ui["rank_body"]),
        ], className="mb-2"),
        html.H6(ui["gaps_title"]),
        dbc.Table([html.Thead(html.Tr([html.Th(s) for s in
                   (ui["th_step"], ui["th_evidence"], ui["th_quoted"])])), html.Tbody(rows)],
                  size="sm", responsive=True, className="mb-2"),
        html.Div([ui["shared_pmids"], *(_links(data["common"]) or [ui["none"]])]),
        html.P(ui["counts_note"]),
        html.H6(ui["questions_title"]),
        html.Div([html.Button(prompt, type="button", className="discovery-followup") for prompt in followups], className="mb-2"),
        html.H6(ui["check_title"], className="border-top pt-3"),
        html.Div(checks, className="d-flex flex-column gap-2"),
        html.Div(ui["checked_prefix"] + screen["checked"] if screen else ui["not_run"],
                 className="mt-2 text-muted"),
        html.Div(ui["screen_note"], className="text-muted"),
    ], className="small text-break")
