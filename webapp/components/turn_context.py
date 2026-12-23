"""Display the scope recorded when a reply was generated."""
from dash import html

_MODES = {"focused": "Answer", "explore": "Explore", "discovery": "Discovery"}


def reply_context(context, language, question):
    zh = language == "Traditional Chinese"
    mode = context.get("mode")
    if mode not in _MODES:
        return html.Small("未記錄分析模式" if zh else "Mode not recorded", className="turn-info"), None
    sub = context.get("literature") == "subnetwork"
    scope = ("子網路文獻" if sub else "全網路文獻") if zh else (
        "Subnetwork" if sub else "Full network")
    details = [scope]
    counts = []
    for key, unit, label in (("articles", "篇文獻", "articles"), ("nodes", "個節點", "nodes"),
                             ("edges", "條連線", "edges"), ("paths", "條路徑", "paths")):
        n = context.get(key)
        if n is not None:
            target = details if key == "articles" else counts
            target.append(f"{n} {unit if zh else label.rstrip('s') if n == 1 else label}")
    cited = context.get("cited")
    if cited is not None:
        details.append(f"引用 {cited} 篇" if zh else f"{cited} cited")
    route = " → ".join(context.get("route") or [])
    header = html.Div([
        html.Strong(_MODES[mode]), " · ".join(details),
        html.Div(route, className="turn-route") if route else None,
        html.Details([html.Summary("網路範圍" if zh else "Graph details"),
                      " · ".join(counts)]) if counts else None,
    ], className="turn-info turn-" + mode)
    target, en, tw = {
        "focused": ("explore", "Explore current network", "探索目前網路"),
        "explore": ("discovery", "Discover hypotheses", "檢視候選假說"),
        "discovery": ("focused", "Refine question", "重新提問"),
    }[mode]
    draft = ""
    if mode == "discovery":
        draft = question
        if route:
            draft = {
                "English": f"What evidence supports or challenges each step in {route}?",
                "Traditional Chinese": f"哪些文獻支持或反駁「{route}」的各個步驟？",
                "Japanese": f"「{route}」の各段階を支持または否定する証拠は何ですか？",
                "Korean": f"{route}의 각 단계를 지지하거나 반박하는 근거는 무엇인가요?",
                "Spanish": f"¿Qué evidencia apoya o contradice cada paso de {route}?",
                "French": f"Quelles données appuient ou contredisent chaque étape de {route} ?",
            }.get(language, question)
    action = html.Button((tw if zh else en) + " → " + _MODES[target], type="button",
                         className="nexia-next", **{"data-mode": target, "data-draft": draft})
    return header, action
