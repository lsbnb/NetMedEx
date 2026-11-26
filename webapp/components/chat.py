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


def create_message_component(
    role: str,
    content: str,
    sources: list[str] | None = None,
    msg_id: str | None = None,
    suggestions: list[str] | None = None,
    paths: list[dict] | None = None,
    language: str | None = None,
):
    """
    Create a chat message component.
    """
    language = language or infer_display_language(content)
    is_user = role == "user"
    base_message_class = "chat-message-user" if is_user else "chat-message-assistant"
    wrapper_class = (
        f"{base_message_class} chat-message-user-anchor mb-3"
        if is_user
        else f"{base_message_class} mb-3"
    )

    # Aggressive Regex for PMID link conversion
    # Matches: PMID: 123456, PMID 123456, PMID123456, [123456], (123456), or bare 7-10 digit numbers
    # It also handles (and removes) redundant parenthetical URLs often appended by LLMs.
    pmid_pattern = r"(?i)\[?\(?(pmid[:\s]?\s*)?(\d{7,10})\)?\]?(?:\s*\((https?://\S+)\))?"

    def replace_pmid(match):
        pmid = match.group(2)
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        # Use native Markdown link syntax — raw HTML <a> tags are stripped by react-markdown's sanitizer.
        # Escaped brackets \[ \] in Markdown link text render as literal [ ] characters.
        return f" [\\[{pmid}\\]]({url}) "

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

    content = normalize_mermaid_blocks(content)

    # Convert study-type labels in brackets to bold plain text so Markdown
    # doesn't treat them as reference links.  Match any [Human...] or [Animal...]
    # variant (including "unspecified", "In vitro", etc.) and CJK equivalents.
    _STUDY_TYPE_LABELS = re.compile(
        r"\[((?:Human|Animal|人類|動物|ヒト|인간|동물)[^\]]{0,60})\]",
        re.IGNORECASE,
    )
    content = _STUDY_TYPE_LABELS.sub(lambda m: f"**({m.group(1)})**", content)

    # Ensure markdown tables have a blank line before and after them so they parse correctly
    lines = content.split("\n")
    new_lines = []
    for idx, line in enumerate(lines):
        if line.strip().startswith("|"):
            if idx > 0 and new_lines[-1].strip() and not new_lines[-1].strip().startswith("|"):
                new_lines.append("")
        elif idx > 0 and new_lines[-1].strip().startswith("|") and line.strip():
            new_lines.append("")
        new_lines.append(line)
    content = "\n".join(new_lines)

    linked_content = re.sub(pmid_pattern, replace_pmid, content)
    linked_content = escape_bare_brackets(linked_content)

    markdown_component = dcc.Markdown(
        linked_content,
        className="message-text m-0",
        dangerously_allow_html=False,
        link_target="_blank",
    )

    if is_user:
        # User Layout: right-aligned bubble with avatar
        avatar = html.Div(
            html.I(className="bi bi-person-fill"), className="chat-avatar user-avatar"
        )
        bubble_content = html.Div(markdown_component, className=f"{base_message_class}-content")
        message_parts = [bubble_content, avatar]
    else:
        # Assistant Layout: full-width bubble with avatar
        avatar = html.Div(
            html.I(className="bi bi-robot"), className="chat-avatar assistant-avatar"
        )

        main_content = content
        if suggestions is None:
            try:
                from webapp.callbacks.chat_callbacks import parse_suggestions
                suggestions, parsed_main = parse_suggestions(content, language=language)
                if parsed_main:
                    main_content = parsed_main
            except Exception:
                suggestions = []

        # Strip mermaid code blocks — we replace them with structured path cards
        main_content = re.sub(r"```mermaid[\s\S]*?```", "", main_content, flags=re.IGNORECASE)
        main_content = normalize_mermaid_blocks(main_content)
        main_content = re.sub(r"[\s\*_#\-]+$", "", main_content).strip()

        # Both PMID link formatting and bracket escaping must be strictly applied
        rendered_content = re.sub(pmid_pattern, replace_pmid, main_content)
        rendered_content = escape_bare_brackets(rendered_content)

        markdown_component = dcc.Markdown(
            rendered_content,
            className="message-text m-0",
            dangerously_allow_html=False,
            link_target="_blank",
        )

        content_children = [markdown_component]

        copy_id_index = msg_id if msg_id else f"copy-{uuid.uuid4().hex[:8]}"
        content_children.append(
            html.Div(
                [
                    html.Pre(content, id=f"copy-text-{copy_id_index}", style={"display": "none"}),
                    html.I(
                        className="bi bi-files text-secondary p-2 js-copy-btn",
                        **{"data-copy-id": copy_id_index},
                        style={"fontSize": "1rem", "cursor": "pointer"},
                        title=chat_label("copy", language),
                    ),
                ],
                style={
                    "textAlign": "right",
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
                if name_clean.lower() not in seen_entities and len(name_clean) >= 2:
                    seen_entities.add(name_clean.lower())
                    entity_names.append(name_clean)

        for m in re.finditer(r"\*\*([A-Za-z0-9_\-\s]{2,25})\*\*", main_content):
            cand = m.group(1).strip()
            if cand.lower() not in seen_entities and cand.lower() not in (
                "evidence source", "key finding", "direct quote", "causal path",
                "graph path", "hypothesis", "hypothesis x", "human", "animal",
                "in vitro", "overall causal confidence", "implication", "layer 1", "layer 2"
            ):
                seen_entities.add(cand.lower())
                entity_names.append(cand)

        entity_btns = []
        msg_tag = msg_id if msg_id else f"new-{uuid.uuid4().hex[:6]}"
        for ent in entity_names[:6]:
            btn_id = {
                "type": "entity-focus-btn",
                "index": f"ent__{msg_tag}__{ent}",
            }
            entity_btns.append(
                html.Button(
                    [
                        html.I(className="bi bi-geo-alt-fill me-1 text-primary"),
                        ent,
                    ],
                    id=btn_id,
                    className="btn btn-outline-secondary btn-sm me-1 mb-1 px-2 py-0 entity-focus-btn rounded-pill",
                    title=f"Locate and focus on '{ent}' in the network view",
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
                path_sections.append(
                    html.Div(
                        [
                            html.Small(
                                [html.I(className="bi bi-search me-1 text-secondary"), "Highlight Entity in Network:"],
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
            source_badges = [
                html.A(
                    dbc.Badge(f"PMID:{pmid}", color="info", className="me-1", pill=True),
                    href=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    target="_blank",
                    style={"textDecoration": "none"},
                )
                for pmid in sources
            ]
            assistant_column.append(
                html.Div(
                    [html.Small("📎 Sources: ", className="text-muted")] + source_badges,
                    className="message-sources mt-2",
                )
            )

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
                    "💬 Welcome to NetMedEx Chat!",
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
        dbc.Checkbox(
            id="chat-use-graph-network",
            label="Use Graph window network",
            value=True,
            className="small mb-1 chat-graph-network-toggle",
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
                                html.I(className="bi bi-chat-dots-fill text-primary me-2"),
                                html.Span("AI Assistant", className="fw-bold modal-title-text"),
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
                                    title="Minimize / 最小化 (保持網絡視野)",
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
                dbc.Checkbox(
                    id="modal-chat-use-graph-network",
                    label="Use Graph window network",
                    value=True,
                    className="small mt-1 mb-0 text-muted chat-graph-network-toggle",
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
                "The conversation is in the AI Assistant at the top right of the network. / 對話在網絡圖右上角的 AI 助手中。",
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
    ],
    id="chat-panel-container",
    style=display.none,
)
