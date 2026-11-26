from types import SimpleNamespace
from unittest.mock import MagicMock

from webapp.llm import LLMClient


def test_translate_to_english_ok_status_on_success():
    """A successful translation call must leave last_translation_status == "ok" so
    chat.py's English Intermediary does not mistake it for a silent fallback."""
    llm = LLMClient()
    llm.provider = "openai"
    llm.api_key = "test-key"
    llm.client = MagicMock()
    llm.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="translated text"))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )

    assert llm.translate_to_english("原始文字") == "translated text"
    assert llm.last_translation_status == "ok"


def test_translate_to_english_unavailable_status_with_no_client():
    """With no client configured, the original text is returned unchanged (existing
    behavior) but last_translation_status must now flag "unavailable" so callers can
    tell this apart from a genuine "already English" no-op."""
    llm = LLMClient()
    llm.client = None
    llm.anthropic_client = None

    original = "請找出與骨質疏鬆相關的機制"
    assert llm.translate_to_english(original) == original
    assert llm.last_translation_status == "unavailable"


def test_translate_to_english_error_status_when_call_raises():
    """An exception during the underlying LLM call must fall back to the original
    text (existing behavior) while flagging last_translation_status == "error"."""
    llm = LLMClient()
    llm.provider = "openai"
    llm.client = MagicMock()
    llm.client.chat.completions.create.side_effect = RuntimeError("boom")

    original = "請找出與骨質疏鬆相關的機制"
    assert llm.translate_to_english(original) == original
    assert llm.last_translation_status == "error"


def test_openai_compatible_completion_records_token_usage():
    llm = LLMClient()
    llm.provider = "openai"
    llm.api_key = "test-key"
    llm.model = "gpt-4o"
    llm.client = MagicMock()
    llm.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=3, total_tokens=15),
    )

    assert llm.chat_completion_text([{"role": "user", "content": "test"}]) == "ok"
    assert llm.last_completion_usage == {
        "input_tokens": 12,
        "output_tokens": 3,
        "total_tokens": 15,
    }
    assert llm.completion_usage_totals == llm.last_completion_usage

    llm.chat_completion_text([{"role": "user", "content": "again"}])
    assert llm.completion_usage_totals == {
        "input_tokens": 24,
        "output_tokens": 6,
        "total_tokens": 30,
    }


def test_reasoning_effort_env_applies_to_gpt5_only(monkeypatch):
    """NETMEDEX_REASONING_EFFORT reaches GPT-5-family calls; unset, nothing changes."""
    from types import SimpleNamespace

    from webapp.llm import LLMClient

    sent = []

    class FakeCompletions:
        def create(self, **kwargs):
            sent.append(kwargs)
            msg = SimpleNamespace(content="ok")
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                                   usage=None)

    def client_for(model):
        c = LLMClient()
        c.provider, c.model, c.api_key = "openai", model, "test-key"
        c.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        return c

    monkeypatch.delenv("NETMEDEX_REASONING_EFFORT", raising=False)
    client_for("gpt-5.6-terra").chat_completion_text([{"role": "user", "content": "q"}])
    assert "reasoning_effort" not in sent[-1]
    monkeypatch.setenv("NETMEDEX_REASONING_EFFORT", "low")
    client_for("gpt-5.6-terra").chat_completion_text([{"role": "user", "content": "q"}])
    assert sent[-1]["reasoning_effort"] == "low"
    assert "max_completion_tokens" in sent[-1]
    assert "max_tokens" not in sent[-1]
    client_for("gpt-6.1-sol").chat_completion_text([{"role": "user", "content": "q"}])
    assert sent[-1]["reasoning_effort"] == "low"
    assert "max_completion_tokens" in sent[-1]
    assert "max_tokens" not in sent[-1]
    assert sent[-1]["temperature"] == 1.0
    client_for("gpt-4o").chat_completion_text([{"role": "user", "content": "q"}])
    assert "reasoning_effort" not in sent[-1]


def test_modifier_qualified_phrase_decomposed_and_zero_hit_relaxation():
    from netmedex.pubtator import _relax_zero_hit_query

    llm = LLMClient()
    llm.provider = "openai"
    llm.api_key = "test-key"
    llm.client = MagicMock()
    llm.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content='"Acute Liver Failure" AND ("sorafenib-resistant hepatocellular carcinoma" OR "SR-HCC") AND (@GENE OR "miRNA" OR "microRNA") AND @CHEMICAL'
                ),
                finish_reason="stop",
            )
        ],
        usage=None,
    )

    cleaned = llm.translate_query_to_boolean(
        "miRNA and compounds related to the treatment of acute liver failure (ALF) and sorafenib-resistant hepatocellular carcinoma (SR-HCC)"
    )
    assert '"sorafenib-resistant hepatocellular carcinoma"' not in cleaned
    assert '("sorafenib" AND "hepatocellular carcinoma")' in cleaned

    relaxed = _relax_zero_hit_query(
        '"Acute Liver Failure" AND ("sorafenib-resistant hepatocellular carcinoma" OR "SR-HCC") AND (@GENE OR "miRNA" OR "microRNA") AND @CHEMICAL'
    )
    assert any('("sorafenib" AND "hepatocellular carcinoma")' in r for r in relaxed)
    assert any('"Acute Liver Failure" OR ' in r for r in relaxed)


def test_anthropic_reply_skips_thinking_blocks():
    """Claude models with thinking put a thinking block before the text block; the
    reply text must come from the text block, not content[0]."""
    llm = LLMClient()
    llm.provider = "anthropic"
    llm.model = "claude-sonnet-5-5"
    llm.anthropic_client = MagicMock()
    llm.anthropic_client.messages.create.return_value = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="let me think"),
            SimpleNamespace(type="text", text=" final answer "),
        ],
        usage=SimpleNamespace(input_tokens=3, output_tokens=5),
        stop_reason="end_turn",
    )

    out = llm._anthropic_chat_completion(
        [{"role": "user", "content": "hi"}], temperature=0, max_tokens=50
    )
    assert out == "final answer"
