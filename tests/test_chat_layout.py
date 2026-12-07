"""Chat panel reply layout: numbered citations, layered sections, summary, quotes."""

import json
import re

from webapp.components import chat_layout as L
from webapp.components.chat import create_message_component

FULL = """## Layer 1 — Evidence-Based Answer

• **chronic stress** —[increases risk of]→ **Alzheimer's disease**
  - **Evidence Source**: [PMID:37779209] **[Human]**
  - **Key Finding**: Stress increased the risk of AD.
  - **Direct Quote**: *"Documented chronic stress increased the risk."*

## Layer 2 — Association / Speculative Inference

Stress may act through allostatic load [PMID:31073376].

## Layer 3 — Causal Biomedical Mechanism

### Hypothesis 1: stress may regulate AD

## Layer 4 — Final Integrated Summary

Chronic stress is a risk factor for AD [PMID:37779209]. It is not a proven sole cause [PMID:37525058; PMID:28781901]. Third sentence. Fourth sentence.

## Layer 5 — Suggested Follow-up Questions

1. What mediates the link?
"""


def _dump(comp) -> str:
    return json.dumps(comp.to_plotly_json(), default=lambda o: o.to_plotly_json()
                      if hasattr(o, "to_plotly_json") else str(o), ensure_ascii=False)


def test_citations_numbered_in_order_of_first_appearance():
    text = "A [PMID:2222222]. B [PMID:1111111; PMID:2222222]."
    order = L.cited_pmids(text)
    assert order == ["2222222", "1111111"]
    out = L.number_citations(text, order, {"1111111": 'Paper "one" (2020)'})
    assert '[PMID:2222222](https://pubmed.ncbi.nlm.nih.gov/2222222/ "PMID 2222222")' in out
    # grouped citations are joined cleanly, quotes in titles are made safe, no space before punctuation
    assert (
        "[PMID:1111111](https://pubmed.ncbi.nlm.nih.gov/1111111/ \"PMID 1111111: Paper 'one' (2020)\") "
        '[PMID:2222222](https://pubmed.ncbi.nlm.nih.gov/2222222/ "PMID 2222222").'
    ) in out
    assert "[\\[1\\]]" not in out
    assert out.rstrip().endswith(").")
    assert ";" not in out


def test_split_layers_and_summary():
    pre, secs = L.split_layers(FULL)
    assert pre == ""
    assert [s["layer"] for s in secs] == [1, 2, 3, 4, 5]
    assert secs[0]["title"] == "Evidence-Based Answer"
    summary = L.summary_from_layers(secs)
    assert summary.startswith("Chronic stress is a risk factor")
    assert "Fourth sentence" not in summary


def test_translated_headers_are_recognised():
    text = "## 直接文獻證據\n\nA\n\n## 整合摘要\n\nB。C。"
    _, secs = L.split_layers(text)
    assert [s["layer"] for s in secs] == [1, 4]


def test_compact_reply_is_not_layered_and_mode_tag_dropped():
    text = "[Direct Answer] Yes, it is [PMID:1234567]."
    assert L.split_layers(text) is None
    assert L.strip_mode_tag(text).startswith("Yes")


def test_quotes_pulled_with_their_finding_and_citation():
    _, secs = L.split_layers(FULL)
    body, quotes = L.pull_quotes(secs[0]["body"])
    assert "Direct Quote" not in body and "Key Finding" in body
    assert quotes == [{"finding": "chronic stress —[increases risk of]→ Alzheimer's disease",
                       "quote": '*"Documented chronic stress increased the risk."*',
                       "cites": "[PMID:37779209]"}]


def test_component_layout_and_copy_text_unchanged():
    comp = create_message_component("assistant", FULL, sources=["37779209", "99999999"], msg_id="m",
                                    suggestions=["What mediates the link?"], language="Traditional Chinese",
                                    pmid_titles={"37779209": "Stress and AD (2023)"})
    dumped = _dump(comp)
    for key in ("answer-summary", "重點摘要", "直接證據", "推論內容", "原文引句（1）", "參考文獻（5）",
                "Stress and AD (2023)", "message-sources"):
        assert key in dumped, key
    assert "延伸問題" not in dumped  # Layer 5 is shown as suggestion buttons instead
    assert "****" not in dumped
    # the copy button still holds the whole reply (quotes, Layer 4, Layer 5, raw PMIDs)
    pre = re.search(r'"children": "(## Layer 1[^"]*(?:\\"[^"]*)*)", "id": "copy-text-m"', dumped)
    assert pre, "copy text"
    for part in ("Direct Quote", "Fourth sentence", "Layer 5", "[PMID:37525058; PMID:28781901]"):
        assert part in pre.group(1), part


def test_layer1_open_others_collapsed():
    comp = create_message_component("assistant", FULL, language="English", suggestions=[])
    d = json.loads(_dump(comp))
    found = {}

    def walk(n):
        if isinstance(n, dict):
            props = n.get("props", {})
            cls = props.get("className") or ""
            if re.search(r"answer-layer-\d", cls):
                found[re.search(r"answer-layer-(\d)", cls).group(1)] = bool(props.get("open"))
            walk(props.get("children"))
        elif isinstance(n, list):
            for c in n:
                walk(c)
    walk(d)
    assert found == {"1": True, "2": False, "3": False, "4": False, "5": False}


def test_empty_graph_layer_is_hidden_and_note_dropped():
    assert L.drop_empty_layer_note("No graph inference paths relevant to this question.") == ""
    assert L.drop_empty_layer_note(
        "No graph inference paths relevant to this question.\n\nStress may act via cortisol.") == "Stress may act via cortisol."
    assert L.drop_empty_layer_note("目前沒有相關的圖譜推論路徑。") == ""
    text = FULL.replace("Stress may act through allostatic load [PMID:31073376].",
                        "No graph inference paths relevant to this question.")
    dumped = _dump(create_message_component("assistant", text, language="English", suggestions=["q"]))
    assert "answer-layer-2" not in dumped and "answer-layer-1" in dumped


def test_entity_buttons_skip_labels_relations_and_fragments():
    for bad in ("-", "may regulate", "increases", "Testable Prediction", "Suggested Validation",
                "Layer 2", "patients", "Hypothesis 1"):
        assert not L.is_entity_label(bad), bad
    for good in ("chronic stress", "allostatic load", "TP53", "miR-21", "Alzheimer's disease", "皮質醇"):
        assert L.is_entity_label(good), good


def test_plain_wording_replaces_internal_terms_but_not_quotes():
    text = ('The supplied abstracts establish X. [Human; system not stated in the supplied abstract] '
            'A graph-supported hypothesis; No claim-safe paths; paths are designated retrieval-only. '
            'Quote: *"the supplied context of the trial was small"*')
    out = L.plain_wording(text)
    assert out.startswith("The retrieved abstracts establish X.")
    assert "not stated in the abstract]" in out
    assert "network-linked hypothesis" in out and "No well-supported paths" in out
    assert "paths are only weakly supported" in out
    assert '"the supplied context of the trial was small"' in out  # quotes stay verbatim


def test_confidence_numbers_get_a_level():
    out = L.plain_wording("- **Path Confidence:** 0.62\n- **Causal Confidence**: 0.3\n- **Overall Causal Confidence**: 0.85")
    assert "**Path Confidence:** Moderate (0.62)" in out
    assert "**Causal Confidence**: Low (0.3)" in out
    assert "High (0.85)" in out
    zh = L.plain_wording("**因果信心度**：0.75", "Traditional Chinese")
    assert "高 (0.75)" in zh
    # already labelled -> unchanged
    assert L.plain_wording("Path Confidence: Moderate (0.62)") == "Path Confidence: Moderate (0.62)"


def test_study_type_badges():
    assert L.study_kind("Human") == ("human", False)
    assert L.study_kind("Animal/In vitro") == ("nonhuman", False)
    assert L.study_kind("Animal/In vivo") == ("nonhuman", False)
    assert L.study_kind("Human / Animal / In vitro: not stated in the abstract") == ("mixed", True)
    assert L.study_kind("Human; experimental system not stated in the retrieved evidence") == ("human", True)
    assert L.study_kind("Human/Animal/In vitro - Review") == ("mixed", False)
    out = L.study_badges('- **Evidence Source**: [PMID:1234567] **(Human)** and **(Animal/In vitro; review)**')
    assert '[👥 Human](#study-human "Study type: Human")' in out
    assert '[🐁 Animal / In vitro](#study-nonhuman "Study type: Animal/In vitro; review")' in out
    zh = L.study_badges("**(人類)**", "Traditional Chinese")
    assert "[👥 人類](#study-human" in zh
    # survives the bracket escaping and citation numbering of the reply pipeline
    from webapp.components.chat import escape_bare_brackets
    rendered = escape_bare_brackets(L.number_citations(out, ["1234567"]))
    assert "[👥 Human](#study-human" in rendered


def test_component_renders_study_badge():
    dumped = _dump(create_message_component("assistant", FULL, language="English", suggestions=["q"]))
    assert "#study-human" in dumped
    assert dumped.count("**(Human)**") == 1  # only in the copy-button text, which stays as written


def test_circrna_seven_digit_id_not_converted_to_pmid():
    text = "關鍵機制為 circ_0001944 / hsa_circ_0001944 / miR-1292-5p [PMID:34988204] 以及 [37248288] (GSE1234567)。"
    order = L.cited_pmids(text)
    assert order == ["34988204", "37248288"]
    out = L.number_citations(text, order)
    assert "circ_0001944" in out
    assert "hsa_circ_0001944" in out
    assert "GSE1234567" in out
    assert "PMID:0001944" not in out
    assert "[PMID:34988204]" in out
    assert "[PMID:37248288]" in out

    # Also verify create_message_component does not mangle circ_0001944
    dumped = _dump(create_message_component("assistant", text, language="Traditional Chinese", suggestions=["q"]))
    assert "circ_0001944" in dumped
    assert "0001944" not in L.cited_pmids(text)


def test_tc_sentence_splitting_and_char_cap():
    long_tc = (
        "## 直接文獻證據\n\n內容。\n\n"
        "## 整合摘要\n\n"
        "第一句總結研究結果。第二句補充機制證據。第三句指出動物模型限制。第四句不應出現。"
    )
    _, secs = L.split_layers(long_tc)
    summary = L.summary_from_layers(secs)
    assert "第一句總結研究結果。" in summary
    assert "第三句指出動物模型限制。" in summary
    assert "第四句不應出現。" not in summary

    single_long = [{"layer": 4, "title": "整合摘要", "body": "甲" * 900}]
    clipped = L.summary_from_layers(single_long, max_chars=200)
    assert len(clipped) <= 200 and clipped.endswith("…")


def test_bare_parenthesized_numbers_not_parsed_as_pmid():
    text = "Study cohort from (20230512) and (1000000) vs (PMID:12345678) and [37248288]."
    assert L.cited_pmids(text) == ["12345678", "37248288"]
    out = L.number_citations(text, ["12345678", "37248288"])
    assert "(20230512)" in out
    assert "(1000000)" in out
    assert "PMID:20230512" not in out
    assert "[PMID:12345678]" in out
    assert "[PMID:37248288]" in out


def test_unlayered_trailing_bold_preserved_and_user_pmid_title():
    comp = create_message_component(
        "assistant", "[Direct Answer] Result is **statistically significant**",
        language="English", suggestions=[],
    )
    dumped = _dump(comp)
    assert "**statistically significant**" in dumped

    user_comp = create_message_component("user", "Check [PMID:37779209] please", language="English")
    user_dumped = _dump(user_comp)
    assert r'\"PMID 37779209\"' in user_dumped


def test_in_vitro_and_clinical_badges_and_tc_empty_layers():
    text = (
        "## 直接文獻證據\n\n"
        "• **Resveratrol** —[inhibits]→ **IL-1β**\n"
        "  - **文獻來源**：[PMID:12345678] **[In vitro]** and **[Clinical]**\n\n"
        "## 關聯推論 / 推測假說\n\n"
        "無相關關聯推論路徑。\n\n"
        "## 因果生物機制假說\n\n"
        "證據不足以形成因果機制假說。\n\n"
        "## 整合摘要\n\n摘要一。摘要二。"
    )
    dumped = _dump(create_message_component("assistant", text, language="Traditional Chinese", suggestions=[]))
    assert "#study-nonhuman" in dumped
    assert "#study-human" in dumped
    assert "answer-layer-2" not in dumped
    assert "answer-layer-3" not in dumped


def test_pull_quotes_ignores_unindented_evidence_and_finding_labels():
    body = (
        "• **SIRT1** —[activates]→ **PGC-1alpha**\n"
        "- **Evidence Source**: [PMID:11111111] **[Animal/In vitro]**\n"
        "- **Key Finding**: SIRT1 activates PGC-1alpha.\n"
        "- **Direct Quote**: *\"SIRT1 increased PGC-1alpha activity.\"*"
    )
    kept, quotes = L.pull_quotes(body)
    assert "Direct Quote" not in kept
    assert quotes == [{
        "finding": "SIRT1 —[activates]→ PGC-1alpha",
        "quote": '*"SIRT1 increased PGC-1alpha activity."*',
        "cites": "[PMID:11111111]",
    }]


def test_language_detection_cjk_threshold_and_biomed_fastpath():
    from unittest.mock import Mock
    from types import SimpleNamespace
    from webapp.chat_language import infer_display_language, resolve_reply_language

    assert infer_display_language("What does 「氣」 mean in this long English biomedical abstract summary?") == "English"
    assert infer_display_language("請解釋 EGFR 的作用機制。") == "Traditional Chinese"

    client = SimpleNamespace(chat_completion_text=Mock(return_value="English"))
    assert resolve_reply_language("miR-134", "Traditional Chinese", client) == "Traditional Chinese"
    assert resolve_reply_language("IL-1β", "Traditional Chinese", client) == "Traditional Chinese"
    assert resolve_reply_language("resveratrol", "Japanese", client) == "Japanese"
    assert client.chat_completion_text.call_count == 0
