from webapp.callbacks.chat_callbacks import parse_suggestions


def test_parse_suggestions_google_loose_header_does_not_fragment_to_and():
    content = (
        "### Evidence-Based Answer\n"
        "BRCA1 is associated with breast neoplasms.\n\n"
        "Suggested Questions: These will focus on the specifics of the cohorts, "
        "the nature of the BRCA1 association (mutations vs. expression), and "
        "the next highest-value validation experiment.\n"
    )

    suggestions, _ = parse_suggestions(content)

    assert len(suggestions) == 3
    assert all(s.strip().lower() not in {"and", "or"} for s in suggestions)


def test_parse_suggestions_explicit_q_format_kept():
    content = (
        "3. Suggested Follow-up Questions\n"
        "[Q1: What evidence supports BRCA1 causality?]\n"
        "[Q2: Which PMIDs provide mechanistic links?]\n"
        "[Q3: What should be validated next?]\n"
    )

    suggestions, _ = parse_suggestions(content)

    assert suggestions == [
        "What evidence supports BRCA1 causality",
        "Which PMIDs provide mechanistic links",
        "What should be validated next",
    ]


def test_parse_suggestions_markdown_bold_formats():
    test_cases = [
        (
            "Suggested Questions:\nQ1: What model? Q2: How might? Q3: What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n**Q1:** What model? **Q2:** How might? **Q3:** What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n**Q1**: What model? **Q2**: How might? **Q3**: What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n[Q1: What model?] [Q2: How might?] [Q3: What gap?]",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n[**Q1**: What model?] [**Q2**: How might?] [**Q3**: What gap?]",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n[**Q1:** What model?] [**Q2:** How might?] [**Q3:** What gap?]",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n**[Q1]**: What model? **[Q2]**: How might? **[Q3]**: What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n**[Q1]:** What model? **[Q2]:** How might? **[Q3]:** What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n[Q1]: What model? [Q2]: How might? [Q3]: What gap?",
            ["What model", "How might", "What gap"]
        ),
        (
            "Suggested Questions:\n[**Q1**]: What model? [**Q2**]: How might? [**Q3**]: What gap?",
            ["What model", "How might", "What gap"]
        ),
    ]

    for tc, expected in test_cases:
        suggestions, before = parse_suggestions(tc)
        assert suggestions == expected
        assert before == "Suggested Questions:"


def test_localized_question_markers_become_suggestions():
    """Regression: the model wrote "[問題一：...]" instead of "[Q1: ...]"; it stayed in
    the answer as a bracketed line that rendered as a page-reloading link."""
    from webapp.callbacks.chat_callbacks import parse_suggestions

    content = "結論。\n\n## 建議問題\n\n[問題一：薑黃如何保護肝細胞？]\n[問題二：心葉青牛膽的機制？]"
    suggestions, body = parse_suggestions(content)
    assert suggestions == ["薑黃如何保護肝細胞", "心葉青牛膽的機制"]
    assert "問題一" not in body


def test_diverse_real_world_suggestion_formats():
    from webapp.callbacks.chat_callbacks import parse_suggestions

    cases = [
        (
            "結論。\n\n## 建議問題\n[建議問題一：薑黃素對神經發炎有何影響？]\n[建議問題二：心葉青牛膽的機制？]",
            ["薑黃素對神經發炎有何影響", "心葉青牛膽的機制"],
            "建議問題一"
        ),
        (
            "結論。\n\n## 建議問題\n1. [薑黃素如何保護肝細胞？]\n2. [心葉青牛膽的機制？]",
            ["薑黃素如何保護肝細胞", "心葉青牛膽的機制"],
            "薑黃素如何保護肝細胞"
        ),
        (
            "結論。\n\n## 建議問題\n[問題 1：薑黃素的作用機制？]\n[問題 2：臨床試驗數據？]",
            ["薑黃素的作用機制", "臨床試驗數據"],
            "問題 1"
        ),
        (
            "結論。\n\n## 建議問題\n[問題一、薑黃素的作用機制？]\n[問題二、臨床試驗數據？]",
            ["薑黃素的作用機制", "臨床試驗數據"],
            "問題一"
        ),
        (
            "Conclusion.\n\n## Suggested Questions\n[Question 1: What is the mechanism?]\n[Question 2: What are the clinical trials?]",
            ["What is the mechanism", "What are the clinical trials"],
            "Question 1"
        ),
        (
            "Conclusion.\n\n## Suggested Questions\n[Q1 - What is the mechanism?]\n[Q2 - What are the clinical trials?]",
            ["What is the mechanism", "What are the clinical trials"],
            "Q1"
        ),
        (
            "Conclusion.\n\n## Suggested Questions\n- [Q1: What is the mechanism?]\n- [Q2: What are the clinical trials?]",
            ["What is the mechanism", "What are the clinical trials"],
            "Q1"
        ),
    ]

    for content, expected, forbidden in cases:
        sugs, body = parse_suggestions(content)
        assert sugs == expected
        assert forbidden not in body


def test_bare_brackets_are_escaped_but_links_and_code_are_not():
    from webapp.components.chat import escape_bare_brackets

    pmid_link = "[\\[37963954\\]](https://pubmed.ncbi.nlm.nih.gov/37963954/)"
    text = f"see [some note] and [Q1]: note and {pmid_link} and [a](https://x)\n```mermaid\nA[label]-->B\n```"
    out = escape_bare_brackets(text)
    assert "\\[some note\\]" in out
    assert "\\[Q1\\]: note" in out
    assert pmid_link in out and "[a](https://x)" in out
    assert "A[label]-->B" in out


def test_parse_suggestions_english_language_never_returns_chinese():
    # Content has accidental Chinese text (e.g. from cited literature author/abstract)
    content = "Some abstract mentioning Beijing University (北京大學) and EGFR.\n\nNo explicit Q1 provided."
    suggestions, _ = parse_suggestions(content, language="English")
    assert len(suggestions) == 3
    # Must be 100% free of Chinese characters
    for s in suggestions:
        assert not any("\u4e00" <= c <= "\u9fff" for c in s), f"Found Chinese in English suggestion: {s}"


def test_clean_english_purity_removes_chinese_headings():
    from netmedex.chat import ChatSession

    text_with_leakage = (
        "## 直接文獻證據\n"
        "• **EGFR** —[inhibits]→ **Tumor** [PMID:1234567]\n\n"
        "## 關聯推論 / 推測假說\n"
        "Some inference.\n\n"
        "## 建議問題：\n"
        "[Q1: What is the next step?]"
    )
    cleaned = ChatSession._clean_english_purity(text_with_leakage)
    assert "## Layer 1 — Evidence-Based Answer" in cleaned
    assert "## Layer 2 — Association / Speculative Inference" in cleaned
    assert "## Layer 5 — Suggested Follow-up Questions" in cleaned
    assert "直接文獻證據" not in cleaned
    assert "關聯推論" not in cleaned


def test_pmid_grounding_english_disclosures_pure_english():
    from netmedex.chat import ChatSession

    eng_refusal = ChatSession._PMID_GROUNDING_REFUSALS["English"]
    assert not any("\u4e00" <= c <= "\u9fff" for c in eng_refusal)

    eng_disc = ChatSession._PMID_GROUNDING_DISCLOSURES["English"].format(pmids="1234567")
    assert not any("\u4e00" <= c <= "\u9fff" for c in eng_disc)
    assert "PMID: 1234567" in eng_disc


def test_strip_message_suggestions_nested_dict():
    import json
    from webapp.callbacks.chat_callbacks import _strip_message_suggestions

    tree = {
        "props": {
            "className": "chat-message-assistant mb-3",
            "children": [
                {"props": {"className": "chat-avatar assistant-avatar"}},
                {
                    "props": {
                        "className": "",
                        "children": [
                            {"props": {"className": "chat-message-assistant-content"}},
                            {"props": {"className": "message-suggestions", "children": ["btn1"]}},
                            {"props": {"className": "message-sources mt-2"}},
                        ],
                    }
                },
            ],
        }
    }
    result = _strip_message_suggestions([tree])
    dumped = json.dumps(result)
    assert "message-suggestions" not in dumped
    assert "chat-avatar assistant-avatar" in dumped
    assert "message-sources" in dumped


def test_strip_message_suggestions_component():
    from webapp.callbacks.chat_callbacks import _strip_message_suggestions
    from webapp.components.chat import create_message_component

    comp = create_message_component("assistant", "test response", suggestions=["Q1", "Q2"])
    stripped = _strip_message_suggestions([comp])

    def find_suggestions(node):
        if not node:
            return False
        if isinstance(node, dict):
            if "message-suggestions" in node.get("props", {}).get("className", ""):
                return True
            children = node.get("props", {}).get("children")
            if isinstance(children, list):
                return any(find_suggestions(c) for c in children)
            return find_suggestions(children)
        if hasattr(node, "className") and "message-suggestions" in (node.className or ""):
            return True
        if hasattr(node, "children"):
            if isinstance(node.children, list):
                return any(find_suggestions(c) for c in node.children)
            return find_suggestions(node.children)
        return False

    assert not find_suggestions(stripped[0])


def test_detect_entity_listing_request_relational_guard():
    from unittest.mock import MagicMock
    from netmedex.chat import ChatSession

    rag_mock = MagicMock()
    rag_mock.documents = []
    llm_mock = MagicMock()

    session = ChatSession(rag_system=rag_mock, llm_client=llm_mock)

    # 1. Pure inventory queries SHOULD trigger listing request
    assert session._detect_entity_listing_request("列出所有 miRNA") == "mirna"
    assert session._detect_entity_listing_request("list all mirna") == "mirna"

    # 2. Relational, mechanistic, or causal queries MUST NOT trigger listing request
    assert (
        session._detect_entity_listing_request(
            "在骨鬆研究中哪一些miRNAs是源自mitochondrial？"
        )
        is None
    )
    assert (
        session._detect_entity_listing_request(
            "哪些 miRNA 調控了 PTEN？"
        )
        is None
    )
    assert (
        session._detect_entity_listing_request(
            "What is the function of miR-21 in osteoporosis?"
        )
        is None
    )



