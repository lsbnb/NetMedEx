from __future__ import annotations

from unittest.mock import MagicMock

from netmedex.chat import ChatSession, _refers_to_displayed_graph


def _make_session(history=None):
    rag = MagicMock()
    rag.documents = {"12345678": MagicMock(weight=1.0, entities=[])}
    rag.get_context.return_value = ("Abstract context for test", ["12345678"])

    llm = MagicMock()
    llm.provider = "openai"
    llm.model = "gpt-4o-mini"
    llm.translate_to_english.return_value = "herbal medicine compounds neurodegeneration"
    llm.last_translation_status = "ok"
    llm.chat_completion_text.return_value = "Mocked synthesis answer [12345678]"

    session = ChatSession(
        rag_system=rag,
        llm_client=llm,
        graph_retriever=None,
        topic="herbal medicine neurodegeneration",
    )
    if history is not None:
        session.history = history
    return session


def test_synthesize_from_view_prompts_are_not_meta_and_refer_to_graph():
    session = _make_session()
    zh_prompt = (
        "請根據目前畫面上策展好的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），"
        "以不重複的精簡報告結構直接回答我的研究問題：「中草藥衍生物如何改善神經退化或失智症狀？」"
        "請先給出 2–3 句核心結論，接著用一張證據分級表清楚區分「多篇原始研究共識／單篇實驗研究／臨床研究／綜述文獻」，"
        "並聚焦指出最關鍵的 1–2 個調控機制與最值得驗證的實驗假說（各段落切勿重複貼上相同內容）。"
    )
    en_prompt = (
        'Based on the currently displayed curated subnetwork (all visible nodes, directional pathways, '
        'bridges, and supporting papers), answer my original research question concisely without repeating '
        'findings across sections: "How do herbal compounds affect neurodegeneration?". Start with a 2–3 '
        'sentence core takeaway, include the compact evidence-tier summary table distinguishing multi-study '
        'original research consensus vs. single-study vs. clinical vs. review-only evidence, and highlight '
        'the top 1–2 regulatory mechanisms with the highest-priority experimental validation hypotheses.'
    )

    assert _refers_to_displayed_graph(zh_prompt) is True
    assert _refers_to_displayed_graph(en_prompt) is True
    assert session._is_meta_instruction(zh_prompt) is False
    assert session._is_meta_instruction(en_prompt) is False


def test_negated_repeat_phrases_are_not_meta():
    session = _make_session()
    assert session._is_meta_instruction("請以不重複的精簡報告呈現調控機制") is False
    assert session._is_meta_instruction("Summarize the findings without repeating the previous section") is False


def test_genuine_meta_instructions_remain_meta():
    session = _make_session()
    assert session._is_meta_instruction("請把上面的回答翻譯成英文") is True
    assert session._is_meta_instruction("請用中文再說一次") is True
    assert session._is_meta_instruction("請用中文") is True
    assert session._is_meta_instruction("Translate the previous reply into Japanese") is True
    assert session._is_meta_instruction("Rephrase the above answer") is True


def test_send_message_never_skips_retrieval_without_prior_assistant_history():
    session = _make_session(history=[])
    result = session.send_message("請把上面的回答翻譯成英文", session_language="Traditional Chinese")
    assert result["success"] is True
    assert session.rag.get_context.called is True


def test_biomedical_question_with_it_in_is_not_meta():
    session = _make_session()
    assert session._is_meta_instruction("Show why metformin inhibits it in cells") is False
    assert session._is_meta_instruction("Display how drug A regulates it in mice") is False
