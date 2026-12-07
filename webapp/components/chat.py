from __future__ import annotations

"""
Chat interface components for RAG-based conversation

This module contains UI components for the chat panel, including
message display, input box, and source citations.
"""

import json
import re
import uuid

import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.chat_language import chat_label, infer_display_language
from webapp.components import chat_layout as layout
from webapp.components.utils import collapsible_section, stat_chip
from webapp.utils import display

# "[some text]" with no "(url)" is a Markdown shortcut reference link: Dash's
# Markdown renders it as a link with no target, and clicking it reloads the page
# (the app falls back to the Search panel). Escape any bracket pair that is not
# part of a real Markdown URL link; fenced code (Mermaid "A[label]" syntax) is left untouched.
_BARE_BRACKETS = re.compile(
    r"(?<!\\)\[([^\[\]\n]+)\](?!\(\s*(?:https?://|#|[a-zA-Z0-9_./]+\)))"
)


def escape_bare_brackets(text: str) -> str:
    parts = text.split("```")
    for i in range(0, len(parts), 2):  # even parts are outside code fences
        parts[i] = _BARE_BRACKETS.sub(r"\\[\1\\]", parts[i])
    return "```".join(parts)


_WEAKEST_LINK_LINE_RE = re.compile(
    r"(?:Weakest\s+Link|最弱環節|最弱リンク|가장\s*약한\s*연결)\s*[:：\*]*\s*([^\n]+)",
    re.IGNORECASE,
)
_BIOMED_ENTITY_RE = re.compile(
    r"\b(?:hsa-|mmu-|rno-)?(?:microRNA|miRNA|miR|lncRNA)[-\s]?\d+[a-z]?(?:-[35]p)?\b"
    r"|\b(?:[A-Z0-9]+[A-Za-z\u0370-\u03ff]|[A-Z])[A-Za-z0-9\u0370-\u03ff]*(?:[-][A-Za-z0-9\u0370-\u03ff]+)+\b"
    r"|\b[A-Z][A-Z0-9\u0370-\u03ff]{1,}\b",
)
_QUOTED_SPAN_RE = re.compile(r"\*\*([^*]{2,40})\*\*|`([^`]{2,40})`")
_WEAKEST_STOP = {"PMID", "DNA", "RNA", "PCR", "ELISA", "CRISPR", "WHO", "FDA", "NIH", "USA", "AND", "NOT"}


def extract_weakest_link_query(text: str) -> str | None:
    """Extract a targeted PubTator3 follow-up query from Layer 3's Weakest Link."""
    if not text:
        return None
    for m in _WEAKEST_LINK_LINE_RE.finditer(text):
        line = re.sub(r"\[?PMID[:\s]*\d+\]?", " ", m.group(1), flags=re.IGNORECASE)
        entities: list[str] = []
        seen: set[str] = set()
        for match in _BIOMED_ENTITY_RE.finditer(line):
            tok = match.group(0).strip(" .,:;()[]*")
            low = tok.lower()
            has_num_or_greek = bool(re.search(r"[\d\u0370-\u03ff]", tok))
            min_len = 2 if has_num_or_greek else 3
            if len(tok) < min_len or tok.upper() in _WEAKEST_STOP or low in seen:
                continue
            seen.add(low)
            entities.append(tok)
            if len(entities) >= 3:
                break
        if len(entities) < 2:
            for qm in _QUOTED_SPAN_RE.finditer(line):
                cand = (qm.group(1) or qm.group(2) or "").strip(" .,:;()[]*：")
                low = cand.lower()
                if not cand or low in seen or cand.upper() in _WEAKEST_STOP or not layout.is_entity_label(cand):
                    continue
                seen.add(low)
                entities.append(cand)
                if len(entities) >= 3:
                    break
        if len(entities) >= 2:
            return " AND ".join(entities)
    return None


def _count_label(text: str, n: int, language: str | None) -> str:
    return f"{text}（{n}）" if language == "Traditional Chinese" else f"{text} ({n})"


def _layered_children(layered, md, language: str | None, skip_followups: bool) -> list:
    """Summary card, then each layer as a <details>: Layer 1 open, the others collapsed."""
    pre, sections = layered
    lab = layout.labels(language)
    plain = layout.PLAIN_TITLES.get(language or "English")
    children = []
    summary = layout.summary_from_layers(sections)
    if summary:
        children.append(
            html.Div(
                [
                    html.Div([html.I(className="bi bi-lightbulb me-1"), lab["summary"]],
                             className="answer-summary-label"),
                    md(summary),
                ],
                className="answer-summary",
            )
        )
    if pre:
        children.append(md(pre))
    for sec in sections:
        n = sec["layer"]
        if n == 5 and skip_followups:
            continue  # shown as suggestion buttons below the reply
        raw_body = layout.drop_empty_layer_note(sec["body"]) if n in (2, 3) else sec["body"]
        if not raw_body:
            continue  # the layer only said there was no relevant graph path
        body, quotes = layout.pull_quotes(raw_body)
        inner = [md(body)] if body.strip() else []
        if quotes:
            inner.append(
                html.Details(
                    [html.Summary(_count_label(lab["quotes"], len(quotes), language)),
                     md(layout.quotes_markdown(quotes))],
                    className="answer-quotes",
                )
            )
        head = [html.Span(plain.get(n) if plain else sec["title"], className="answer-layer-title")]
        if n in (2, 3):
            head.append(html.Small(lab["inferred"], className="answer-layer-hint"))
        children.append(
            html.Details(
                [html.Summary(head), html.Div(inner, className="answer-layer-body")],
                open=(n == 1),
                className=f"answer-layer answer-layer-{n}",
            )
        )
    return children


def _reference_list(pmids: list[str], titles: dict | None, language: str | None):
    """Referenced papers in citation order (collapsed), labeled directly by PMID."""
    items = []
    for p in pmids:
        title = str((titles or {}).get(p) or "").strip()
        url = f"https://pubmed.ncbi.nlm.nih.gov/{p}/"
        li = [
            html.A(
                f"PMID:{p}",
                href=url,
                target="_blank",
                className="ref-pmid-badge me-2",
            )
        ]
        if title:
            li.append(html.A(title, href=url, target="_blank", className="text-body text-decoration-none"))
        items.append(html.Li(li))
    return html.Details(
        [html.Summary(_count_label(layout.labels(language)["refs"], len(pmids), language)),
         html.Ul(items, className="answer-ref-list")],
        className="message-sources answer-refs mt-2",
    )


def create_message_component(
    role: str,
    content: str,
    sources: list[str] | None = None,
    msg_id: str | None = None,
    suggestions: list[str] | None = None,
    paths: list[dict] | None = None,
    language: str | None = None,
    pmid_titles: dict | None = None,
    view_snapshot: dict | None = None,
):
    """
    Create a chat message component.

    Assistant replies: PMID citations render as direct clickable `[PMID:xxxxxxxx]` pills with
    titles on hover from `pmid_titles`; a layered (Full mode) reply gets a summary card on top
    with Layer 1 open and the other layers collapsed, and references are listed in citation order.
    Only the display changes; the copy button keeps the reply text as written.
    """
    raw_content = content or ""
    language = language or infer_display_language(raw_content)
    is_user = role == "user"
    base_message_class = "chat-message-user" if is_user else "chat-message-assistant"
    wrapper_class = (
        f"{base_message_class} chat-message-user-anchor mb-3"
        if is_user
        else f"{base_message_class} mb-3"
    )

    def replace_pmid(match):
        pmid = match.group(2)
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        # Use native Markdown link syntax — raw HTML <a> tags are stripped by react-markdown's sanitizer.
        # Escaped brackets \[ \] in Markdown link text render as literal [ ] characters.
        return f' [\\[{pmid}\\]]({url} "PMID {pmid}") '

    def normalize_mermaid_blocks(text: str) -> str:
        """Wrap plain Mermaid graph syntax into fenced ```mermaid blocks."""
        if not text or "```mermaid" in text:
            return text
        # Common Mermaid graph starts: graph LR/TD/TB/BT/RL
        pattern = re.compile(
            r"(^|\n)(graph\s+(?:LR|TD|TB|BT|RL)\b[\s\S]*?)(?=\n(?:\*\*|###|\Z))",
            flags=re.IGNORECASE,
        )

        def _wrap(match):
            prefix = match.group(1)
            block = match.group(2).strip()
            return f"{prefix}```mermaid\n{block}\n```"

        return re.sub(pattern, _wrap, text, count=1)

    def pad_markdown_tables(text: str) -> str:
        """Ensure markdown tables have a blank line before and after them so they parse correctly."""
        lines = text.split("\n")
        new_lines = []
        for idx, line in enumerate(lines):
            if line.strip().startswith("|"):
                if idx > 0 and new_lines[-1].strip() and not new_lines[-1].strip().startswith("|"):
                    new_lines.append("")
            elif idx > 0 and new_lines[-1].strip().startswith("|") and line.strip():
                new_lines.append("")
            new_lines.append(line)
        return "\n".join(new_lines)

    # Convert study-type labels in brackets to bold plain text so Markdown
    # doesn't treat them as reference links.  Match any [Human...], [Animal...],
    # [In vitro...], [In vivo...], [Clinical...] variant and CJK equivalents.
    _STUDY_TYPE_LABELS = re.compile(
        r"(?:\*\*)?\[((?:Human|Animal|In\s+vitro|In\s+vivo|Clinical|人類|動物|細胞|臨床|ヒト|인간|동물)[^\]]{0,60})\](?:\*\*)?",
        re.IGNORECASE,
    )

    if is_user:
        user_display = pad_markdown_tables(
            _STUDY_TYPE_LABELS.sub(lambda m: f"**({m.group(1)})**", normalize_mermaid_blocks(raw_content))
        )
        linked_content = layout.PMID_RE.sub(replace_pmid, user_display)
        linked_content = escape_bare_brackets(linked_content)

        markdown_component = dcc.Markdown(
            linked_content,
            className="message-text m-0",
            dangerously_allow_html=False,
            link_target="_blank",
        )
        # User Layout: right-aligned bubble with avatar (plus optional graph snapshot card on the left)
        avatar = html.Div(
            html.I(className="bi bi-person-fill"), className="chat-avatar user-avatar"
        )
        bubble_content = html.Div(markdown_component, className=f"{base_message_class}-content")
        snapshot_card = None
        if isinstance(view_snapshot, dict) and (view_snapshot.get("thumbnail") or view_snapshot.get("state")):
            import json as _json

            state = view_snapshot.get("state") or {}
            thumb = view_snapshot.get("thumbnail")
            n_nodes = state.get("node_count") or len(state.get("visible_raw_ids") or [])
            n_edges = state.get("edge_count") or len(state.get("visible_edge_pairs") or [])
            if language == "Traditional Chinese":
                cap_text = f"{n_nodes} 節點 · {n_edges} 邊 · ↺ 還原"
                tip_text = "點擊讓 Graph 回到當時精選的子網路狀態"
                alt_text = "擷取的圖譜檢視"
            else:
                cap_text = f"{n_nodes} nodes · {n_edges} edges · ↺ Restore"
                tip_text = "Click to restore the Graph to this curated view state"
                alt_text = "Captured graph view"
            card_children = []
            if isinstance(thumb, str) and thumb.startswith("data:image/"):
                card_children.append(
                    html.Img(
                        src=thumb,
                        className="chat-view-snapshot-img",
                        alt=alt_text,
                    )
                )
            card_children.append(
                html.Div(
                    [html.I(className="bi bi-diagram-3 me-1"), html.Span(cap_text)],
                    className="chat-view-snapshot-caption",
                )
            )
            snapshot_card = html.Button(
                card_children,
                type="button",
                className="chat-view-snapshot-card",
                title=tip_text,
                **{"data-snapshot-state": _json.dumps(state, ensure_ascii=False)},
            )
        if snapshot_card is not None:
            message_parts = [
                html.Div(
                    [snapshot_card, bubble_content],
                    className="chat-message-user-with-snapshot",
                ),
                avatar,
            ]
        else:
            message_parts = [bubble_content, avatar]
    else:
        # Assistant Layout: full-width bubble with avatar
        avatar = html.Div(
            html.Img(src="/assets/nexia-icon.png?v=2", alt="NEXIA", className="nexia-avatar-img"),
            className="chat-avatar assistant-avatar",
        )

        # Keep copy text free of plain_wording / study_badges / table / mermaid display mutations.
        copy_content = _STUDY_TYPE_LABELS.sub(lambda m: f"**({m.group(1)})**", raw_content)

        main_content = raw_content
        if suggestions is None:
            try:
                from webapp.callbacks.chat_callbacks import parse_suggestions
                suggestions, parsed_main = parse_suggestions(raw_content, language=language)
                if parsed_main:
                    main_content = parsed_main
            except Exception:
                suggestions = []

        main_content = _STUDY_TYPE_LABELS.sub(lambda m: f"**({m.group(1)})**", main_content)
        main_content = pad_markdown_tables(main_content)
        # Strip mermaid code blocks — we replace them with structured path cards
        main_content = re.sub(r"```mermaid[\s\S]*?```", "", main_content, flags=re.IGNORECASE)
        main_content = re.sub(r"(?:\n\s*(?:-{3,}|#{1,6})\s*)+$", "", main_content).strip()

        # Plain wording for display (internal terms, confidence levels); copy text stays as written.
        main_content = layout.study_badges(layout.plain_wording(main_content, language), language)
        # Citation order in order of first appearance; the reference list uses the same order.
        cite_order = layout.cited_pmids(main_content)

        def _md(text: str) -> dcc.Markdown:
            return dcc.Markdown(
                escape_bare_brackets(layout.number_citations(text, cite_order, pmid_titles)),
                className="message-text m-0",
                dangerously_allow_html=False,
                link_target="_blank",
            )

        layered = layout.split_layers(main_content)
        if layered:
            content_children = _layered_children(
                layered, _md, language, skip_followups=bool(suggestions)
            )
        else:
            content_children = [_md(layout.strip_mode_tag(main_content))]

        copy_id_index = msg_id if msg_id else f"copy-{uuid.uuid4().hex[:8]}"
        weakest_q = extract_weakest_link_query(main_content or raw_content)
        footer_items = [
            html.Pre(copy_content, id=f"copy-text-{copy_id_index}", style={"display": "none"}),
        ]
        if weakest_q:
            wl_label = (
                f"補查最弱環節：{weakest_q}"
                if language == "Traditional Chinese"
                else f"Supplement Weakest Link: {weakest_q}"
            )
            wl_title = (
                "將此最弱環節實體配對預填至搜尋面板，以補充檢索 PubTator3 文獻證據"
                if language == "Traditional Chinese"
                else "Pre-fill this weakest-link entity pair in the Search panel to fetch supplementary PubTator3 evidence"
            )
            footer_items.append(
                html.Button(
                    [html.I(className="bi bi-search me-1"), wl_label],
                    className="btn btn-outline-primary btn-sm rounded-pill py-0 px-2 me-auto js-weakest-link-btn",
                    style={"fontSize": "0.75rem"},
                    title=wl_title,
                    **{"data-followup-query": weakest_q},
                )
            )
        footer_items.append(
            html.I(
                className="bi bi-files text-secondary p-2 js-copy-btn",
                **{"data-copy-id": copy_id_index},
                style={"fontSize": "1rem", "cursor": "pointer"},
                title=chat_label("copy", language),
            )
        )
        content_children.append(
            html.Div(
                footer_items,
                className="d-flex align-items-center justify-content-end gap-2",
                style={
                    "marginTop": "8px",
                    "borderTop": "1px solid #f0f0f0",
                    "paddingTop": "6px",
                },
            )
        )

        bubble_content = html.Div(
            [html.Div(content_children, className="message-bubble clearfix")],
            className=f"{base_message_class}-content",
        )
        assistant_column = [bubble_content]

        # Path Focus Buttons (synchronizing Chat with Cytoscape Network)
        candidate_paths = list(paths or [])
        if not candidate_paths and main_content:
            # Fallback: extract explicit paths from main_content
            path_pattern = re.compile(
                r"(?:\*\*|\*|#|-)?\s*(?:Graph Path|圖譜路徑|Causal Path|因果路徑|Causal Chain|因果鏈|Path|路徑)[:：]\s*([^\n]+)",
                re.IGNORECASE,
            )
            for m in path_pattern.finditer(main_content):
                line = m.group(1).strip()
                parts = re.split(r"\s*(?:→|->|—\[[^\]]*\]→|—[^-]*—>)\s*", line)
                clean = [re.sub(r"[`\*_]", "", p).strip() for p in parts if p.strip()]
                if len(clean) >= 2:
                    candidate_paths.append({
                        "names": clean,
                        "path": clean,
                        "hop_count": len(clean) - 1,
                    })

        valid_paths = []
        seen_p = set()
        for p in candidate_paths:
            p_names = p.get("names") or p.get("path") or []
            clean_names = [str(x).strip() for x in p_names if str(x).strip()]
            if len(clean_names) < 2:
                continue
            chain_label = " → ".join(clean_names[:3])
            if chain_label in seen_p:
                continue
            seen_p.add(chain_label)
            valid_paths.append((p, clean_names, chain_label))
            if len(valid_paths) >= 4:
                break

        if valid_paths:
            path_btns = []
            for i, (p, clean_names, chain_label) in enumerate(valid_paths):
                display_label = " → ".join(
                    (n[:18] + "…" if len(n) > 20 else n) for n in clean_names[:3]
                )
                path_dict = {**p, "path": p.get("path", clean_names), "names": clean_names}
                path_dict_json = json.dumps(path_dict)
                p_data_nodes = json.dumps(p.get("path", clean_names))
                p_data_names = json.dumps(p.get("names", clean_names))
                msg_tag = msg_id if msg_id else f"new-{uuid.uuid4().hex[:6]}"
                btn_id = {
                    "type": "path-focus-btn",
                    "index": f"path__{msg_tag}__{i}__DATA__{path_dict_json}",
                }
                path_btns.append(
                    html.Button(
                        [
                            html.I(className="bi bi-diagram-3 me-1 text-warning"),
                            display_label,
                            html.Small(
                                chat_label("query" if p.get("source") == "query_context" else
                                           "evidence" if p.get("source") == "citation_support" else
                                           "network", language),
                                className="d-block text-muted small",
                            ),
                        ],
                        id=btn_id,
                        className="btn btn-light btn-sm me-2 mb-2 px-3 py-1 path-focus-btn rounded-pill border shadow-sm",
                        title=f"{chat_label('focus', language)}: {chain_label}",
                        **{"aria-pressed": "false"},
                        **{
                            "data-path-nodes": p_data_nodes,
                            "data-path-names": p_data_names,
                            "data-path-json": path_dict_json,
                        },
                    )
                )

        entity_names = []
        seen_entities = set()
        for p, clean_names, _ in valid_paths:
            for name in clean_names:
                name_clean = name.strip()
                if name_clean.lower() not in seen_entities and layout.is_entity_label(name_clean):
                    seen_entities.add(name_clean.lower())
                    entity_names.append(name_clean)

        for m in re.finditer(r"\*\*([A-Za-z0-9_\-/\s\u0370-\u03ff\u4e00-\u9fff]{2,25})\*\*", main_content):
            cand = m.group(1).strip()
            if cand.lower() not in seen_entities and layout.is_entity_label(cand):
                seen_entities.add(cand.lower())
                entity_names.append(cand)

        entity_btns = []
        msg_tag = msg_id if msg_id else f"new-{uuid.uuid4().hex[:6]}"
        for ent in entity_names[:8]:
            btn_id = {
                "type": "entity-focus-btn",
                "index": f"ent__{msg_tag}__{ent}",
            }
            ent_title = (
                f"在網路中定位並聚焦「{ent}」"
                if language == "Traditional Chinese"
                else f"Locate and focus on '{ent}' in the network view"
            )
            entity_btns.append(
                html.Button(
                    [
                        html.I(className="bi bi-geo-alt-fill me-1 text-primary"),
                        ent,
                    ],
                    id=btn_id,
                    className="btn btn-outline-secondary btn-sm me-1 mb-1 px-2 py-0 entity-focus-btn rounded-pill",
                    title=ent_title,
                    **{"data-entity": ent},
                    style={"fontSize": "0.78rem"},
                )
            )

        if valid_paths or entity_btns:
            path_sections = []
            if valid_paths:
                path_sections.append(
                    html.Div(
                        [
                            html.Small(
                                [html.I(className="bi bi-crosshair me-1 text-primary"), chat_label("focus", language)],
                                className="text-primary fw-bold",
                            ),
                            html.Div(path_btns, className="d-flex flex-wrap gap-1 mt-1"),
                        ]
                    )
                )
            if entity_btns:
                highlight_label = chat_label("highlight_entity", language) or "Highlight Entity in Network:"
                path_sections.append(
                    html.Div(
                        [
                            html.Small(
                                [html.I(className="bi bi-search me-1 text-secondary"), highlight_label],
                                className="text-muted fw-bold d-block mt-2",
                            ),
                            html.Div(entity_btns, className="d-flex flex-wrap gap-1 mt-1 align-items-center"),
                        ]
                    )
                )

            assistant_column.append(
                html.Div(
                    [
                        html.Div(
                            path_sections,
                            className="message-path-focus mt-2 pt-2 border-top",
                        )
                    ]
                )
            )

        if suggestions:
            suggestion_btns = [
                dbc.Button(
                    q,
                    id={
                        "type": "suggested-question",
                        "index": f"suggest-{msg_id}-{i}" if msg_id else f"suggest-new-{i}",
                    },
                    color="light",
                    size="sm",
                    className="me-2 mb-2 px-3 text-start suggested-question-btn rounded-pill",
                )
                for i, q in enumerate(suggestions[:3])
            ]
            assistant_column.append(
                html.Div(
                    [
                        html.Div(suggestion_btns, className="d-flex flex-wrap gap-1 mt-3"),
                    ],
                    className="message-suggestions",
                )
            )

        if sources:
            ref_order = cite_order + [str(p) for p in sources if str(p) not in cite_order]
            assistant_column.append(_reference_list(ref_order, pmid_titles, language))

        message_parts = [
            avatar,
            html.Div(assistant_column, style={"maxWidth": "100%", "width": "100%"}),
        ]

    return html.Div(message_parts, className=wrapper_class)


# Chat messages container
chat_messages = html.Div(
    id="chat-messages",
    className="chat-messages-container",
    style={
        "height": "380px",
        "overflowY": "auto",
        "scrollBehavior": "smooth",
        "border": "1px solid #ddd",
        "borderRadius": "8px",
        "padding": "15px",
        "backgroundColor": "#f8f9fa",
        "display": "flex",
        "flexDirection": "column",  # Oldest messages at the top, newest at bottom
    },
    children=[
        html.Div(
            [
                html.Div(
                    "💬 Welcome to NetMedEx V2.1 Chat!",
                    className="text-primary fw-bold text-center mb-2",
                ),
                html.Div(
                    "All literature abstracts in this network are automatically indexed in Hybrid RAG. "
                    "Ask any question directly below, or select a sub-network to focus your inquiry.",
                    className="text-muted text-center small",
                ),
            ],
            id="chat-welcome-message",
        )
    ],
)

# Chat input area
chat_input = html.Div(
    [
        dbc.InputGroup(
            [
                dbc.Textarea(
                    id="chat-input-box",
                    placeholder="Ask any question about the network mechanisms or biomedical literature...",
                    disabled=False,
                    rows=3,
                    style={
                        "resize": "vertical",
                        "overflowY": "auto",
                    },
                ),
                dbc.Button(
                    html.I(className="bi bi-arrow-up"),
                    id="chat-send-btn",
                    color="primary",
                    disabled=False,
                    className="chat-send-button",
                    style={"height": "44px", "width": "44px", "alignSelf": "end"},
                ),
            ],
            className="mb-2",
        ),
        html.Div(
            [
                dbc.Checkbox(
                    id="chat-use-graph-network",
                    label="Use Graph window network",
                    value=True,
                    className="small mb-0 chat-graph-network-toggle",
                ),
                html.Span(
                    dbc.Checkbox(
                        id="chat-enable-auditor",
                        label="🛡️ Audit report (Critic Agent)",
                        value=False,
                        className="small mb-0 chat-graph-network-toggle",
                    ),
                    title="Run a second-pass Scientific Auditor (using the Verifier LLM configured in Settings) to check Review-as-Causal, formulation, and In silico rigor",
                ),
            ],
            className="d-flex flex-wrap align-items-center gap-3 mb-1",
        ),
        html.Div(
            [
                html.Small(
                    "💡 Tip: Press Enter to send, Shift+Enter for a new line",
                    className="text-muted",
                    id="chat-input-hint",
                ),
                dcc.Loading(
                    id="chat-loading",
                    type="dot",
                    children=html.Div(id="chat-processing-status", className="small text-muted"),
                    style={"marginLeft": "10px"},
                ),
            ],
            className="d-flex justify-content-between align-items-center",
        ),
    ],
    className="chat-input-area",
)

# ---- Chat tab: stats bar + collapsible Scope section (same look as Graph tab) --
chat_stats_bar = html.Div(
    [
        stat_chip("bi-file-earmark-text", "chat-abstract-count", "articles"),
        stat_chip("bi-circle-fill", "chat-node-count", "nodes"),
        stat_chip("bi-share", "chat-edge-count", "edges"),
        html.I(
            className="bi bi-info-circle graph-stat-info",
            id="selection-summary-info",
        ),
        dbc.Tooltip(
            "Literature currently in the Chat scope. By default Chat answers across the whole "
            "indexed network; select nodes/edges in the graph and click the Scope button to "
            "narrow it to that sub-network.",
            target="selection-summary-info",
            placement="bottom",
        ),
    ],
    id="chat-selection-summary",
    className="graph-stats-bar",
)

scope_section = collapsible_section(
    "chat-section-scope",
    "bi-bullseye",
    "Scope",
    "full network or selected sub-network",
    [
        dbc.Button(
            [html.I(className="bi bi-globe me-2"), "Scope: No Network Loaded"],
            id="analyze-selection-btn",
            color="secondary",
            outline=True,
            className="w-100 mb-2",
            disabled=True,
        ),
        html.Div(
            [
                dbc.Progress(
                    id="chat-analyze-progress",
                    value=0,
                    striped=True,
                    animated=True,
                    color="success",
                    className="chat-analyze-progress-bar mb-1",
                    style={"height": "6px", "borderRadius": "3px"},
                ),
                html.Div(
                    "🔬 Analyzing selection...",
                    id="chat-analyze-status-text",
                    className="small text-center mt-1",
                    style={"fontSize": "0.75rem"},
                ),
            ],
            id="chat-analyze-progress-container",
            style={"display": "none"},
            className="mb-2",
        ),
        dbc.Button(
            [html.I(className="bi bi-globe me-2"), "Reset to Full Network"],
            id="chat-reset-scope-btn",
            color="info",
            outline=True,
            size="sm",
            className="w-100",
            style={"display": "none"},
            title="Restore all network literature, even while nodes remain selected",
        ),
    ],
    is_open=True,
)

# Conversation header: title + compact action buttons (were three full-width buttons).
chat_toolbar = html.Div(
    [
        html.Span(
            [html.I(className="bi bi-chat-dots me-2"), "Conversation"],
            className="chat-toolbar-title",
        ),
        html.Div(
            [
                dbc.Button(
                    [html.I(className="bi bi-trash me-1"), "Clear"],
                    id="clear-chat-btn",
                    size="sm",
                    className="chat-tool-btn",
                    style=display.none,
                    title="Clear the conversation",
                ),
                dbc.Button(
                    [html.I(className="bi bi-box-arrow-up-right me-1"), "Pop out"],
                    id="expand-chat-btn",
                    size="sm",
                    className="chat-tool-btn",
                    title="Pop out Chat into a strip on the right of the page (won't block the network graph)",
                ),
                dbc.Button(
                    [html.I(className="bi bi-download me-1"), "Save"],
                    id="download-chat-btn",
                    size="sm",
                    className="chat-tool-btn",
                    title="Download the chat history",
                ),
                dcc.Download(id="download-chat-history"),
            ],
            className="chat-toolbar-actions",
        ),
    ],
    className="chat-toolbar",
)


# Independent Floating Chat Window (Completely outside dbc.Modal; zero blocking backdrop)
chat_modal = html.Div(
    [
        html.Div(className="chat-strip-resizer", title="Drag to resize / 拖曳調整寬度"),
        # Window Header
        html.Div(
            dbc.Row(
                [
                    dbc.Col(
                        html.Div(
                            [
                                html.I(
                                    className="bi bi-grip-vertical me-2 drag-handle-icon",
                                    title="Drag to move window",
                                    style={"cursor": "grab", "fontSize": "1.15rem"},
                                ),
                                html.Img(
                                    src="/assets/nexia-icon.png?v=2",
                                    alt="NEXIA",
                                    className="nexia-header-icon me-2",
                                ),
                                html.Span("NEXIA", className="fw-bold modal-title-text"),
                                html.Span(
                                    "Scope: Full Network",
                                    id="floating-chat-scope-badge",
                                    className="badge bg-secondary ms-2 small",
                                    title="Current chat context scope",
                                ),
                            ],
                            className="d-flex align-items-center",
                        ),
                        className="flex-grow-1",
                    ),
                    dbc.Col(
                        html.Div(
                            [
                                dbc.Button(
                                    html.I(className="bi bi-trash"),
                                    id="modal-clear-chat-btn",
                                    color="link",
                                    className="floating-win-btn me-1",
                                    title="Clear conversation / 清除對話紀錄",
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-window", id="floating-chat-layout-icon"),
                                    id="floating-chat-layout-btn",
                                    color="link",
                                    className="floating-win-btn me-1",
                                    title="Switch to a floating window / 切換為浮動視窗",
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-layout-sidebar-inset-reverse"),
                                    id="floating-chat-dock-btn",
                                    color="link",
                                    className="floating-win-btn me-1",
                                    title="Dock back to sidebar / 釘回側欄",
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-dash-lg", id="floating-chat-minimize-icon"),
                                    id="floating-chat-minimize-btn",
                                    color="link",
                                    className="floating-win-btn me-1",
                                    title="Minimize / 最小化 (保持網路視野)",
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrows-fullscreen", id="floating-chat-maximize-icon"),
                                    id="floating-chat-maximize-btn",
                                    color="link",
                                    className="floating-win-btn me-1",
                                    title="Maximize / Restore Size / 最大化與還原",
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-x-lg"),
                                    id="close-modal-btn",
                                    color="link",
                                    className="floating-win-btn close-btn",
                                    title="Minimize the assistant / 收合 AI 助手",
                                ),
                            ],
                            className="d-flex align-items-center ms-auto",
                        ),
                        width="auto",
                    ),
                ],
                className="w-100 align-items-center g-0 pe-1",
            ),
            id="chat-modal-header",
            className="floating-chat-header py-2 px-3",
        ),
        # Window Body
        html.Div(
            id="modal-chat-content",
            style={
                "minHeight": "250px",
                "display": "flex",
                "flexDirection": "column",
                "overflowY": "auto",
            },
            className="floating-chat-body p-3",
        ),
        # Asked once per network before the first question: answer from the
        # network on screen, or ask something else (clientside_scripts_v10.js).
        html.Div(
            [
                html.Div(id="chat-start-choice-text", className="chat-start-choice-text"),
                html.Div(
                    [
                        dbc.Button(
                            [html.I(className="bi bi-diagram-3 me-1"), html.Span(id="chat-start-analyze-label")],
                            id="chat-start-analyze",
                            size="sm",
                            color="primary",
                            className="me-2",
                        ),
                        dbc.Button(
                            [html.I(className="bi bi-chat-text me-1"), html.Span(id="chat-start-other-label")],
                            id="chat-start-other",
                            size="sm",
                            color="secondary",
                            outline=True,
                        ),
                    ],
                    className="d-flex flex-wrap gap-1",
                ),
            ],
            id="chat-start-choice",
            className="chat-start-choice",
        ),
        # Window Footer
        html.Div(
            [
                dbc.Row(
                    [
                        dbc.Col(
                            dbc.Textarea(
                                id="modal-chat-input",
                                placeholder="Ask a question about the network...",
                                rows=3,
                                style={"resize": "vertical", "overflowY": "auto"},
                            ),
                            className="flex-grow-1",
                        ),
                        dbc.Col(
                            dbc.Button(
                                html.I(className="bi bi-arrow-up"),
                                id="modal-chat-send-btn",
                                color="primary",
                                className="chat-send-button",
                                style={"height": "44px", "width": "44px"},
                            ),
                            width="auto",
                        ),
                        dbc.Col(
                            dcc.Loading(
                                id="modal-chat-loading",
                                type="dot",
                                children=html.Div(
                                    id="modal-chat-processing-status", className="small text-muted"
                                ),
                            ),
                            width="auto",
                        ),
                    ],
                    className="w-100 align-items-center g-2",
                ),
                html.Div(
                    [
                        dbc.Checkbox(
                            id="modal-chat-use-graph-network",
                            label="Use Graph window network",
                            value=True,
                            className="small mb-0 text-muted chat-graph-network-toggle",
                        ),
                        html.Span(
                            dbc.Checkbox(
                                id="modal-chat-enable-auditor",
                                label="🛡️ Audit report (Critic Agent)",
                                value=False,
                                className="small mb-0 text-muted chat-graph-network-toggle",
                            ),
                            title="Run a second-pass Scientific Auditor (using the Verifier LLM configured in Settings)",
                        ),
                    ],
                    className="d-flex flex-wrap align-items-center gap-3 mt-1 mb-0",
                ),
            ],
            id="chat-modal-footer",
            className="floating-chat-footer py-2 px-3",
        ),
    ],
    id="chat-modal",
    # A resident AI assistant at the top right of the network (floats over the
    # canvas); the layout button switches to a free floating window.
    className="independent-floating-chat is-assistant",
    style={"display": "none"},
)

# Main chat panel
chat_panel = html.Div(
    [
        chat_stats_bar,
        scope_section,
        html.Div(id="chat-status", className="chat-status small"),
        chat_toolbar,
        # Shown instead of the conversation while it is open beside the network.
        html.Div(
            [
                html.I(className="bi bi-layout-sidebar-reverse me-2"),
                "The conversation is in the AI Assistant at the top right of the network.",
            ],
            className="chat-strip-hint",
        ),
        html.Div(id="chat-context-banner", className="chat-context-banner", style=display.none),
        chat_messages,
        chat_input,
        dcc.Store(id="chat-session-active", data=False),
        dcc.Store(id="chat-history-store", data=[]),
        dcc.Store(id="selected-edges-data", data=None),
        dcc.Store(id="suggested-question-store", data=None),
        dcc.Store(id="chat-scope-state", data="full"),
        # A path clicked in a reply, and the server's answer (chat_path_show.py)
        dcc.Store(id="chat-path-request", data=None),
        dcc.Store(id="chat-path-result", data=None),
        dcc.Store(id="chat-path-ack", data=None),
        # Nodes shown / highlighted in the Network panel, for questions about "this graph"
        dcc.Store(id="chat-visible-subnetwork", data=None),
        # Pending & restore requests for Synthesize Answer from View graph snapshots
        dcc.Store(id="pending-view-snapshot", data=None),
        dcc.Store(id="restore-view-snapshot-request", data=None),
    ],
    id="chat-panel-container",
    style=display.none,
)
