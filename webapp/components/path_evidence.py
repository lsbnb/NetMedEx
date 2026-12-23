"""Expandable, read-only explanations beside the existing path controls."""

from dash import html

from netmedex.path_evidence import TIERS


def _reference(pmid):
    if not pmid.isdecimal():
        return html.Span(pmid, className="me-1")
    return html.A(
        f"PMID {pmid}",
        href=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        target="_blank",
        rel="noopener noreferrer",
        className="me-1",
    )


def _context_badge(text, bg, fg, border):
    return html.Span(
        text,
        className="ms-1 px-1 rounded",
        style={
            "fontSize": "0.7rem",
            "fontWeight": "600",
            "backgroundColor": bg,
            "color": fg,
            "border": f"1px solid {border}",
            "whiteSpace": "nowrap",
        },
    )


def _context_badges(info):
    chips = []
    if info.get("review_only"):
        chips.append(_context_badge("Review-only", "#fef3c7", "#92400e", "#fcd34d"))
    if info.get("cross_species_mismatch"):
        note = info.get("cross_species_note") or "Cross-species"
        chips.append(_context_badge(note, "#ffe4e6", "#9f1239", "#fda4af"))
    oppose = int(info.get("oppose_pmids") or 0)
    if oppose > 0:
        support = int(info.get("support_pmids") or 0)
        chips.append(
            _context_badge(f"Support: {support} · Oppose: {oppose}", "#f1f5f9", "#334155", "#cbd5e1")
        )
    return chips


def evidence_details(names, info, balanced_cost=None):
    tier = info["tier"]
    steps = info["steps"]
    badges = _context_badges(info)
    summary = [
        html.Strong(TIERS[tier]),
        " · View evidence",
        " · Review" if info["caution"] else "",
        *badges,
    ]
    body = [html.Summary(summary)]
    body.append(html.Div(f"Forward quotes · {info['quoted']} of {len(steps)} steps"))
    if balanced_cost is not None:
        body.append(html.Div(f"Balanced cost · {balanced_cost:.3f} (lower ranks first on ties)"))
    if info["nodes"]:
        body.append(html.Div("Intermediate or alias matches · " + ", ".join(info["nodes"])))
    for term, pmid in sorted(info["titles"].items()):
        body.append(html.Div([f"Title match · {term} · ", _reference(pmid)]))
    if not info["nodes"] and not info["titles"]:
        body.append(html.Div("No question term matched beyond the endpoints."))
    if len(steps) > 1:
        if info["common"]:
            body.append(
                html.Div(
                    [
                        "Forward quotes across all steps · ",
                        *map(_reference, sorted(info["common"])[:5]),
                    ]
                )
            )
        else:
            body.append(html.Div("No single PMID has forward quotes for every step."))
    for i, step in enumerate(steps):
        left, right = names[i : i + 2]
        body.append(html.Strong(f"{i + 1}. {left} — {right}"))
        if step["null"]:
            body.append(
                html.Div(["No effect reported · ", *map(_reference, sorted(step["null"])[:5])])
            )
        if step["mixed"]:
            body.append(html.Div("Opposing regulatory signs reported. Check study conditions."))
        if step["reverse"]:
            body.append(html.Div("Reverse direction reported. Check the arrow."))
        if not step["forward"]:
            body.append(html.Div("No aligned forward quote."))
        for forward, events in ((True, step["forward"]), (False, step["reverse"])):
            a, b = (left, right) if forward else (right, left)
            # Include a representative of each relation before repeating one sign.
            examples = list(dict.fromkeys(r for r, _ in events))
            first = [next(pair for pair in events if pair[0] == rel) for rel in examples]
            for relation, pmid in (first + [pair for pair in events if pair not in first])[:3]:
                body.append(html.Div([f"{a} {relation} {b} · ", _reference(pmid)]))
                body.append(html.Blockquote(step["quotes"][forward, relation, pmid]))
            if len(events) > 3:
                body.append(html.Small(f"Showing 3 of {len(events)} relation and paper pairs."))
        if not step["quotes"] and step["papers"]:
            papers = sorted(step["papers"])
            body.append(
                html.Div([f"Linked articles ({len(papers)}) · ", *map(_reference, papers[:5])])
            )
    body.append(
        html.Small(
            "Check experimental context. Step evidence alone cannot establish a causal chain."
        )
    )
    return html.Details(body, className=f"path-evidence tier-{tier} w-100")
