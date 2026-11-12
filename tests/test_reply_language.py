"""Chat replies are written in the language of the question."""

import re

from netmedex.chat import ChatSession

MIXED = """## 直接文獻證據

• **Resveratrol** —[treats]→ **Alzheimer's Disease**
 - **Evidence Source**: [PMID:38504306] **[Human / Animal]**
 - **Key Finding**: Resveratrol has been shown to be effective in treating Alzheimer's Disease by reducing neuroinflammation.
 - **Direct Quote**: *"All six systematic and meta-analysis reviews concluded that RV can be effective."*

## 整合摘要
1. Resveratrol reduces neuroinflammation and other pathological features in models of the disease [PMID:38504306].
"""

CHINESE = """## 直接文獻證據

• **Resveratrol** —[treats]→ **Alzheimer's Disease**
 - **文獻來源**：[PMID:38504306] **[Human / Animal]**
 - **關鍵發現**：Resveratrol 透過降低 neuroinflammation 與 amyloid-beta 沉積，改善 Alzheimer's disease 的病理特徵。
 - **原文引述**：*"All six systematic and meta-analysis reviews unanimously concluded that RV can be effective."*

## 關聯推論 / 推測假說 ⚠️ [Text-Only Causal Inference — No Directional Graph Edges]
- Resveratrol → SIRT1 → miR-134: [PMID:35059981], relation: downregulates

## 整合摘要
1. 直接證據顯示 Resveratrol 經由 SIRT1/miR-134/GSK3beta 減輕 neuroinflammation [PMID:35059981]。
"""

ENGLISH = """## Layer 1 — Evidence-Based Answer
• **Resveratrol** —[treats]→ **Alzheimer's Disease**
 - **Key Finding**: Resveratrol reduces neuroinflammation in animal models of the disease.
 - **Direct Quote**: *"白藜蘆醇 was given orally."*
"""


def test_mixed_reply_is_detected_for_a_chinese_question():
    assert ChatSession._reply_language_mismatch(MIXED, "Traditional Chinese")


def test_chinese_reply_with_english_names_and_quotes_is_accepted():
    assert not ChatSession._reply_language_mismatch(CHINESE, "Traditional Chinese")
    assert not ChatSession._reply_language_mismatch(ENGLISH, "English")


def test_chinese_prose_in_an_english_reply_is_detected():
    text = ENGLISH + "\n白藜蘆醇可以降低神經發炎反應的程度。\n此結果在動物模型中得到驗證。\n"
    assert ChatSession._reply_language_mismatch(text, "English")


def test_english_prose_in_a_spanish_reply_is_detected():
    text = (
        "El resveratrol reduce la neuroinflamación en modelos animales de la enfermedad.\n"
        "Resveratrol has been shown to reduce the inflammation that is associated with the disease.\n"
        "These findings are consistent with the results that were reported in the earlier studies.\n"
    )
    assert ChatSession._reply_language_mismatch(text, "Spanish")
    assert not ChatSession._reply_language_mismatch(text.split("\n")[0], "Spanish")


class _FakeLLM:
    """Translates by turning every English word of the masked text into 譯."""

    model = "gpt-4o-mini"

    def __init__(self, reply=None, fail=False, drop_tokens=False):
        self.reply, self.fail, self.drop_tokens, self.calls = reply, fail, drop_tokens, []

    def chat_completion_text(self, messages, **kwargs):
        self.calls.append(messages)
        if self.fail:
            raise RuntimeError("down")
        if self.reply is not None:
            return self.reply
        out = re.sub(r"[A-Za-z]{2,}", "譯", messages[1]["content"])
        if self.drop_tokens:
            out = re.sub(r"⟦\d+⟧", "", out)
        return "<thinking_english>x</thinking_english>" + out


def _session(llm):
    s = ChatSession.__new__(ChatSession)
    s.llm = llm
    return s


def test_entity_names_pmids_and_markers_are_protected():
    masked, kept = ChatSession._protect_spans(MIXED)
    assert "Resveratrol" in kept and "Alzheimer's Disease" in kept and "[PMID:38504306]" in kept
    assert "Evidence Source" not in kept  # labels are translated
    assert "Key Finding" in masked
    assert ChatSession._restore_spans(masked, kept) == (MIXED, len(kept))


def test_mismatched_reply_is_translated_once_with_names_kept():
    llm = _FakeLLM()
    out = _session(llm)._ensure_reply_language(MIXED, "Traditional Chinese")
    assert len(llm.calls) == 1 and "Traditional Chinese" in llm.calls[0][0]["content"]
    assert "**Resveratrol** —[譯]→ **Alzheimer's Disease**" in out
    assert "[PMID:38504306]" in out and "thinking_english" not in out
    assert not ChatSession._reply_language_mismatch(out, "Traditional Chinese")


def test_matching_reply_is_not_translated_and_failures_keep_the_original():
    llm = _FakeLLM(reply="unused")
    assert _session(llm)._ensure_reply_language(CHINESE, "Traditional Chinese") == CHINESE
    assert llm.calls == []
    for bad in (_FakeLLM(fail=True), _FakeLLM(reply="短"), _FakeLLM(drop_tokens=True)):
        assert _session(bad)._ensure_reply_language(MIXED, "Traditional Chinese") == MIXED
