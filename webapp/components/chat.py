from __future__ import annotations

"""
Chat interface components for RAG-based conversation

This module contains UI components for the chat panel, including
message display, input box, and source citations.
"""

import re
import uuid

import dash_bootstrap_components as dbc
from dash import dcc, html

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
):
    """
    Create a chat message component.
    """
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
        r"\[((?:Human|Animal|人類|動物|ヒト|인간|동物)[^\]]{0,60})\]",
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
                suggestions, parsed_main = parse_suggestions(content)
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
                        title="Copy Response",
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

# Selection info panel
selection_info = html.Div(
    [
        html.Div(
            [
                html.Div(
                    [
                        html.H6("🎯 Chat Scope & Selection", className="mb-0"),
                        html.Span(
                            [
                                html.I(
                                    className="bi bi-info-circle ms-2 text-muted",
                                    id="selection-summary-info",
                                    style={"cursor": "pointer", "fontSize": "0.9rem"},
                                ),
                                dbc.Tooltip(
                                    "By default, Chat is ready to answer questions across the entire indexed network. "
                                    "If you select nodes/edges in the graph, click 'Focus Chat on Selection' to narrow "
                                    "the literature scope to that specific sub-network.",
                                    target="selection-summary-info",
                                    placement="right",
                                ),
                            ]
                        ),
                    ],
                    className="d-flex align-items-center mb-3",
                ),
                dbc.Row(
                    [
                        dbc.Col(
                            [
                                html.Div(
                                    [
                                        html.Span("Articles: ", className="text-muted small"),
                                        html.Span(
                                            "All", id="chat-abstract-count", className="fw-bold"
                                        ),
                                    ]
                                ),
                            ],
                            width=4,
                        ),
                        dbc.Col(
                            [
                                html.Div(
                                    [
                                        html.Span("Nodes: ", className="text-muted small"),
                                        html.Span("All", id="chat-node-count", className="fw-bold"),
                                    ]
                                ),
                            ],
                            width=4,
                        ),
                        dbc.Col(
                            [
                                html.Div(
                                    [
                                        html.Span("Edges: ", className="text-muted small"),
                                        html.Span("All", id="chat-edge-count", className="fw-bold"),
                                    ]
                                ),
                            ],
                            width=4,
                        ),
                    ]
                ),
            ],
            id="chat-selection-summary",
            className="mb-3",
        ),
        dbc.Button(
            [html.I(className="bi bi-globe me-2"), "Scope: Full Network (Ready)"],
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
                    className="text-muted small text-center mt-1",
                    style={"fontSize": "0.75rem"},
                ),
            ],
            id="chat-analyze-progress-container",
            style={"display": "none"},
            className="mb-2",
        ),
        dbc.Button(
            [html.I(className="bi bi-trash me-2"), "Clear Chat"],
            id="clear-chat-btn",
            color="secondary",
            outline=True,
            size="sm",
            className="w-100",
            style=display.none,
        ),
        dbc.Button(
            [html.I(className="bi bi-arrows-angle-expand me-2"), "Expand Chat"],
            id="expand-chat-btn",
            color="primary",
            outline=True,
            size="sm",
            className="w-100 mt-1",
        ),
        dbc.Button(
            [html.I(className="bi bi-download me-2"), "Download History"],
            id="download-chat-btn",
            color="info",
            outline=True,
            size="sm",
            className="w-100 mt-1",
        ),
        dcc.Download(id="download-chat-history"),
        html.Div(id="chat-status", className="mt-2 small"),
    ],
    className="param",
)

# Chat Modal (for expanded view)
chat_modal = dbc.Modal(
    [
        dbc.ModalHeader(dbc.ModalTitle("Chat History"), close_button=True),
        dbc.ModalBody(
            id="modal-chat-content",
            style={
                "minHeight": "400px",
                "display": "flex",
                "flexDirection": "column",
                "overflowY": "auto",
            },
        ),
        dbc.ModalFooter(
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Textarea(
                            id="modal-chat-input",
                            placeholder="Ask a question...",
                            rows=2,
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
                    dbc.Col(
                        dbc.Button(
                            "Close",
                            id="close-modal-btn",
                            color="secondary",
                            outline=True,
                        ),
                        width="auto",
                    ),
                ],
                className="w-100 align-items-center g-2",
            )
        ),
    ],
    id="chat-modal",
    size="xl",
    is_open=False,
    scrollable=True,
)

# Main chat panel
chat_panel = html.Div(
    [
        selection_info,
        html.Div(id="chat-context-banner", className="chat-context-banner", style=display.none),
        html.Hr(),
        chat_messages,
        html.Hr(),
        chat_input,
        chat_modal,
        dcc.Store(id="chat-session-active", data=False),
        dcc.Store(id="chat-history-store", data=[]),
        dcc.Store(id="selected-edges-data", data=None),
        dcc.Store(id="suggested-question-store", data=None),
        dcc.Store(id="chat-scope-state", data="full"),
    ],
    id="chat-panel-container",
    style=display.none,
)
