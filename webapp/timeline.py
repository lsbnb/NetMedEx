"""Evidence differences recorded at integration time, shared with offline reports."""

import re

from dash import html

from netmedex.relation_types import is_directional_relation, normalize_relation_type


def inventory(graph):
    return [
        len(graph.graph.get("pmid_title") or {}),
        graph.number_of_nodes(),
        graph.number_of_edges(),
    ]


def assertions(data):
    """Keep direction only for evidence-backed, directional events."""
    rows = set()
    for pmid, group in ((data or {}).get("mechanism_events") or {}).items():
        if not isinstance(group, dict):
            continue
        for event in group.values():
            if not isinstance(event, dict) or not event.get("evidence"):
                continue
            a, b = event.get("source_id"), event.get("target_id")
            rel = normalize_relation_type(event.get("relation") or "")
            if a is not None and b is not None and is_directional_relation(rel):
                rows.add((str(pmid), rel, str(a), str(b)))
    event_labels = {(x[0], x[1]) for x in rows}
    for pmid, labels in ((data or {}).get("relations") or {}).items():
        for label in [labels] if isinstance(labels, str) else labels or []:
            rel = normalize_relation_type(str(label))
            if (str(pmid), rel) not in event_labels:
                rows.add((str(pmid), rel, "", ""))
    return rows


def change(graph, u, v, state, old, fresh, before, added):
    names = {str(n): str(graph.nodes[n].get("name") or n) for n in (u, v)}

    def events(rows, allowed):
        return [
            [names[a], rel, names[b], p]
            for p, rel, a, b in sorted(rows)
            if p in allowed and a in names and b in names and a != b
        ]

    prior = assertions(old)
    delta = assertions(fresh) - prior
    return {
        "pair": [names[str(u)], names[str(v)]],
        "state": state,
        "before": events(prior, before),
        "added": events(delta, added),
        "reprocessed": events(delta, before),
        "pmids": sorted({p for p, *_ in delta if p in added}),
        "previous_pmids": sorted({p for p, *_ in delta if p in before}),
    }


def evidence_rounds(meta):
    for item in meta.get("supplement_rounds") or []:
        review = item.get("review") or {}
        yield {
            "number": item["number"],
            "question": item["question"],
            "date": item.get("integrated_at"),
            "pmids": item.get("new_pmids", []),
            "before": item.get("before"),
            "after": item.get("after"),
            "duplicates": item.get("duplicates"),
            "changes": item.get("changes", []),
            "counts": {
                k: item.get(k + "_edges") for k in ("new", "extended", "conflict", "reextracted")
            },
            "status": review.get("status"),
            "checked": [
                str(p) for p in review.get("checked", []) if str(p) in item.get("new_pmids", [])
            ],
            "next": review.get("next_question"),
            "findings": [
                {k: f.get(k) for k in ("pmid", "quote", "assessment")}
                for f in review.get("findings", [])
                if str(f.get("pmid")) in item.get("new_pmids", [])
            ],
        }


def conversation_evolution(messages, archive, latest):
    """Link actual answer excerpts to the network revision available at the time."""
    from webapp.components.chat import extract_weakest_link_query

    rounds = {key: v["graph"]["round"] for v in archive for key in v["ids"]}
    question = ""
    for i, row in enumerate(messages):
        text = row.get("full_content") or row["content"]
        if row["role"] == "user":
            question = text
            continue
        excerpt = " ".join(
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.startswith(("#", "```", "[Q"))
        )
        excerpt = re.sub(r"\*\*", "", excerpt)
        yield {
            "round": rounds.get(row.get("msg_id"), latest),
            "turn": i,
            "excerpt": excerpt[:240] + ("…" if len(excerpt) > 240 else ""),
            "gap": extract_weakest_link_query(text, question=question),
        }
        question = ""


def render_timeline(graph, evolution=()):
    meta = graph.graph
    zh = meta.get("language") == "Traditional Chinese"

    def t(zh_text, en):
        return zh_text if zh else en

    def link(p):
        return (
            html.A(
                f"PMID {p} ",
                href=f"https://pubmed.ncbi.nlm.nih.gov/{p}/",
                target="_blank",
                rel="noopener noreferrer",
            )
            if str(p).isdigit()
            else None
        )

    def totals(values):
        return " · ".join(
            f"{v} {k[:-1] if not zh and v==1 else k}"
            for v, k in zip(
                values, t(["篇", "節點", "連線"], ["articles", "nodes", "edges"]), strict=True
            )
        )

    labels = {
        "new": t("新增", "New"),
        "extended": t("補強", "Extended"),
        "conflict": t("方向衝突", "Conflicting signs"),
        "reextracted": t("重新擷取", "Re-extracted"),
    }
    status = {
        "reviewed": t("AI 判讀，尚需核對原文", "AI assessment · check sources"),
        "duplicate": t("無新增文獻", "No new papers"),
        "offline": t("未執行 AI 複查", "AI review unavailable"),
        "failed": t("複查未完成", "Review failed"),
        "no_abstract": t("無新摘要", "No new abstracts"),
        "unverified": t("尚未驗證", "Unverified"),
    }
    rounds = list(evidence_rounds(meta))
    body = [
        html.Strong(meta.get("query") or meta.get("question")),
        html.Div(totals(inventory(graph))),
    ]
    history = []
    for entry in evolution:
        name = t("原始圖譜", "Initial graph") if not entry["round"] else f"#{entry['round']}"
        history.append(html.P([html.Strong(f"{name} · {entry['turn']+1} "), entry["excerpt"]]))
        if entry.get("gap"):
            history.append(
                html.Button(
                    [t("當時的待查問題 · ", "Gap at this turn · "), entry["gap"]],
                    className="btn btn-sm btn-outline-primary js-weakest-link-btn text-start",
                    **{"data-followup-query": entry["gap"]},
                )
            )
    if history:
        body.append(
            html.Details(
                [
                    html.Summary(
                        t("研究記憶 · 歷次回答摘錄", "Research memory · answer excerpts")
                    ),
                    *history,
                ],
                className="nexia-round",
            )
        )
    if not rounds:
        body.append(
            html.Small(t("原始圖譜，尚未整合補查。", "Initial graph · no supplements integrated."))
        )
    for r in reversed(rounds):
        rows = [html.Summary(f"#{r['number']} · {r['question']}"), html.Small(r["date"])]
        if r["before"] and r["after"]:
            rows.append(html.Div(totals(r["before"]) + " → " + totals(r["after"])))
        rows.append(
            html.Div(
                " · ".join(f"{labels[k]} {n}" for k, n in r["counts"].items() if n is not None)
            )
        )
        rows.append(
            html.Details(
                [
                    html.Summary(
                        f"+{len(r['pmids'])} PMID · {r['duplicates'] if r['duplicates'] is not None else '—'} "
                        + t("重複", "duplicates")
                    ),
                    *map(link, r["pmids"]),
                ]
            )
        )
        if not r["changes"] and any(r["counts"].values()):
            rows.append(
                html.Small(
                    t("舊紀錄未保存逐邊比較。", "No per-edge history for this older round.")
                )
            )
        for delta in sorted(r["changes"], key=lambda d: d["state"] != "conflict"):
            parts = [html.Summary(labels[delta["state"]] + " · " + " — ".join(delta["pair"]))]
            for key, label, pmids in [
                ("before", t("原有", "Prior"), []),
                ("added", t("新增", "New"), delta["pmids"]),
                (
                    "reprocessed",
                    t("既有文獻重擷取", "Existing paper reprocessed"),
                    delta.get("previous_pmids", []),
                ),
            ]:
                events = delta.get(key, [])
                for a, rel, b, p in events:
                    parts.append(html.Div([f"{label} · {a} → {b} ({rel}) ", link(p)]))
                for p in sorted(set(pmids) - {e[3] for e in events}):
                    parts.append(
                        html.Div(
                            [label + " · " + t("未標示方向 ", "Direction unavailable "), link(p)]
                        )
                    )
            rows.append(html.Details(parts))
        rows.append(html.Strong(status.get(r["status"], t("未評估", "Unassessed"))))
        if r["checked"]:
            rows.append(
                html.Details(
                    [
                        html.Summary(
                            t("AI 送審摘要", "Abstracts sent for AI review")
                            + f" · {len(r['checked'])}/{len(r['pmids'])}"
                        ),
                        *map(link, r["checked"]),
                    ]
                )
            )
        for finding in r["findings"]:
            rows.append(
                html.Blockquote(
                    [link(finding["pmid"]), finding["quote"], html.Div(finding["assessment"])]
                )
            )
        rows.append(
            html.Button(
                [t("繼續補查 · ", "Follow up · "), r["next"] or r["question"]],
                className="btn btn-sm btn-outline-primary js-weakest-link-btn text-start",
                **{"data-followup-query": r["next"] or r["question"]},
            )
        )
        body.append(html.Details(rows, open=r is rounds[-1], className="nexia-round"))
    return t(
        f"研究歷程 · {len(rounds)} 輪補查",
        f"Research timeline · {len(rounds)} {'round' if len(rounds)==1 else 'rounds'}",
    ), body
