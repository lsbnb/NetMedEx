"""CJK literature-search queries must reach PubTator3 as English keywords.

Regression: a Chinese question was translated into an English *question*
("How does X regulate Y through Z to achieve W?"), which PubTator3's free-text
search matches far more narrowly (270 vs ~760 articles for the example below),
and a failed/empty translation sent raw CJK text (0 articles).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from webapp.llm import (
    LLMClient,
    contains_cjk,
    is_reasoning_model_name,
    keywordize_search_query,
    strip_cjk_glosses,
)

ZH = (
    "Resveratrol（白藜蘆醇）如何透過 microRNA 調控 Neuroinflammation（神經發炎）"
    "以達到 Alzheimer's Disease（阿茲海默症）的神經保護？"
)


def _response(content, finish_reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _client(*contents, model="gpt-4o-mini", provider="openai"):
    llm = LLMClient()
    llm.provider = provider
    llm.api_key = "test-key"
    llm.model = model
    llm.client = MagicMock()
    llm.client.chat.completions.create.side_effect = [
        c if isinstance(c, SimpleNamespace) else _response(c) for c in contents
    ]
    return llm


def test_strip_cjk_glosses_keeps_user_english_terms():
    assert strip_cjk_glosses(ZH) == "Resveratrol microRNA Neuroinflammation Alzheimer's Disease"


def test_keywordize_removes_question_scaffolding():
    q = "How does resveratrol regulate neuroinflammation through microRNAs to achieve neuroprotection in Alzheimer's disease?"
    assert keywordize_search_query(q) == "resveratrol neuroinflammation microRNAs neuroprotection Alzheimer's disease"


def test_keywordize_keeps_symbols_and_drops_modifier_suffix():
    assert keywordize_search_query("IL-6 and TNF-α in COVID-19?") == "IL-6 TNF-α COVID-19"
    assert keywordize_search_query("Resveratrol-mediated microRNA") == "Resveratrol microRNA"


def test_keywordize_leaves_boolean_queries_alone():
    q = '"Icariin" AND (osteoblast OR osteogenesis)'
    assert keywordize_search_query(q) == q


def test_search_translation_returns_english_keywords():
    llm = _client("Resveratrol microRNA neuroinflammation neuroprotection Alzheimer's disease")
    out = llm.translate_search_query_to_english(ZH)
    assert out == "Resveratrol microRNA neuroinflammation neuroprotection Alzheimer's disease"
    assert llm.last_translation_status == "ok"


def test_search_translation_keywordizes_a_sentence_answer():
    llm = _client("How does resveratrol regulate neuroinflammation via microRNA in Alzheimer's disease?")
    assert llm.translate_search_query_to_english(ZH) == "resveratrol neuroinflammation microRNA Alzheimer's disease"


def test_empty_translation_falls_back_to_user_english_terms():
    llm = _client("")
    out = llm.translate_search_query_to_english(ZH)
    assert out == "Resveratrol microRNA Neuroinflammation Alzheimer's Disease"
    assert not contains_cjk(out)
    assert llm.last_translation_status == "error"


def test_partial_cjk_translation_never_returns_cjk():
    llm = _client("Resveratrol 神經保護 Alzheimer's disease")
    out = llm.translate_search_query_to_english(ZH)
    assert not contains_cjk(out)
    assert "microRNA" in out and "Resveratrol" in out


def test_no_client_uses_user_english_terms():
    llm = LLMClient()
    llm.client = None
    llm.anthropic_client = None
    assert llm.translate_search_query_to_english(ZH) == "Resveratrol microRNA Neuroinflammation Alzheimer's Disease"
    assert llm.last_translation_status == "unavailable"


def test_pure_cjk_without_client_returns_empty():
    llm = LLMClient()
    llm.client = None
    llm.anthropic_client = None
    assert llm.translate_search_query_to_english("骨質疏鬆的基因") == ""


def test_open_weight_reasoning_models_are_detected():
    assert is_reasoning_model_name("gpt-oss:120b")
    assert is_reasoning_model_name("deepseek-r1:70b")
    assert is_reasoning_model_name("gpt-5.6-terra")
    assert not is_reasoning_model_name("gpt-4o-mini")
    assert not is_reasoning_model_name("llama3.1:70b")


def test_empty_length_truncation_is_retried_for_any_model():
    """A local reasoning model that spends its whole budget on hidden reasoning
    returns "" with finish_reason=length; that must be retried, not returned."""
    llm = _client(_response("", finish_reason="length"), "Resveratrol microRNA", model="gpt-oss:120b", provider="local")
    assert llm.chat_completion_text([{"role": "user", "content": "x"}], max_tokens=200) == "Resveratrol microRNA"
    second_call = llm.client.chat.completions.create.call_args_list[1].kwargs
    assert second_call["max_tokens"] >= 2048


def test_keywordize_drops_cjk_translated_nominal_scaffolding():
    q = "What is the function and symptom pathway of Resveratrol activity in Alzheimer's disease?"
    assert keywordize_search_query(q) == "Resveratrol Alzheimer's disease"


def test_japanese_and_korean_search_queries_translated_and_stripped():
    ja = "Resveratrol（レスベラトロール）の神経炎症における機能と症状への効果は？"
    ko = "알츠하이머병에서 Resveratrol（레스베라트롤）의 신경염증 조절 기능은?"
    assert strip_cjk_glosses(ja) == "Resveratrol"
    assert keywordize_search_query(ko) == "Resveratrol"

    llm_ja = _client("Resveratrol neuroinflammation")
    assert llm_ja.translate_search_query_to_english(ja) == "Resveratrol neuroinflammation"
    assert llm_ja.last_translation_status == "ok"

    llm_ko = _client("Resveratrol Alzheimer's disease neuroinflammation")
    assert llm_ko.translate_search_query_to_english(ko) == "Resveratrol Alzheimer's disease neuroinflammation"
    assert llm_ko.last_translation_status == "ok"

