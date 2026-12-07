from __future__ import annotations

import logging
import os
import re

import requests
from openai import OpenAI

try:
    import anthropic as _anthropic

    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Non-English (CJK) search-query helpers
# ---------------------------------------------------------------------------
# CJK ideographs, kana, hangul and full-width CJK punctuation.
_CJK_CHARS = re.compile(
    r"[　-〿぀-ヿ㐀-䶿一-鿿가-힯豈-﫿＀-￯]"
)
# A parenthetical gloss that contains CJK text, e.g. "（白藜蘆醇）" or "(神經發炎)".
_CJK_GLOSS = re.compile(r"[（(][^（()）]*" + _CJK_CHARS.pattern + r"[^（()）]*[）)]")

# Question / connective words that turn a translated question into a narrower
# free-text PubTator3 search ("How does X regulate Y through Z to achieve W?").
# Content words (diseases, processes such as "neuroprotection") are kept.
_SEARCH_FILLER_WORDS = frozenset(
    """
    a an the and or not is are was were be been being am do does did done can could should would
    will shall may might must what whats which who whom whose why how where when whether
    of in on at by from to into onto through via with without within for about between among
    against across during under over upon as than then so such that this these those it its
    their there here also both either neither each any all some more most very just only
    achieve achieves achieving achieved reach reaching attain attaining
    regulate regulates regulated regulating regulation modulate modulates modulating modulation
    mediate mediates mediated mediating influence influences influencing affect affects affecting
    role roles effect effects mechanism mechanisms relationship relationships relation relations
    function functions symptom symptoms level levels activity activities expression expressions
    pathway pathways study studies analysis analyses
    involved involve involves involving associated association contribute contributes contributing
    exert exerts exerting lead leads leading result results resulting provide provides providing
    explain describe discuss please tell show give list find
    """.split()
)


_MODIFIER_SUFFIX = re.compile(
    r"-(?:mediated|induced|dependent|related|associated|based|driven|regulated|derived)$",
    re.IGNORECASE,
)


def contains_cjk(text: str | None) -> bool:
    return bool(text) and bool(_CJK_CHARS.search(text))


def strip_cjk_glosses(text: str) -> str:
    """Drop CJK parenthetical glosses and any remaining CJK characters.

    "Resveratrol（白藜蘆醇）如何透過 microRNA" -> "Resveratrol microRNA"
    """
    text = _CJK_GLOSS.sub(" ", text or "")
    text = _CJK_CHARS.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


_META_BOOLEAN_TERMS = {
    "regulatory network", "regulatory networks", "regulation network", "regulation networks",
    "control network", "control networks", "molecular network", "molecular networks",
    "signaling network", "signaling networks", "interaction network", "interaction networks",
    "biological network", "biological networks", "gene network", "gene networks",
    "network", "networks", "mechanism", "mechanisms", "molecular mechanism", "molecular mechanisms",
    "pathway", "pathways", "signaling pathway", "signaling pathways", "signal transduction",
    "effect", "effects", "therapeutic effect", "therapeutic effects", "efficacy", "role", "roles",
    "regulation", "regulatory", "signaling",
}


def _split_top_level_and(query: str) -> list[str]:
    """Split a boolean query on top-level ``AND`` operators, preserving parentheses."""
    s = str(query or "").strip()
    if not s:
        return []
    parts: list[str] = []
    depth = 0
    in_quote = False
    buf: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
            i += 1
            continue
        if not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and s[i : i + 3].upper() == "AND":
                prev_ok = i == 0 or s[i - 1].isspace() or s[i - 1] == ")"
                next_ok = i + 3 == n or s[i + 3].isspace() or s[i + 3] == "("
                if prev_ok and next_ok:
                    chunk = "".join(buf).strip()
                    if chunk:
                        parts.append(chunk)
                    buf = []
                    i += 3
                    continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _is_meta_boolean_clause(clause: str) -> bool:
    """Return True if every term in an AND-clause is a generic analysis-goal meta phrase."""
    c = clause.strip()
    while c.startswith("(") and c.endswith(")"):
        c = c[1:-1].strip()
    if not c:
        return True
    atoms = [a.strip().strip('"').strip("'").lower() for a in re.split(r"\bOR\b", c, flags=re.IGNORECASE)]
    atoms = [a for a in atoms if a]
    return bool(atoms) and all(a in _META_BOOLEAN_TERMS for a in atoms)


def strip_meta_boolean_clauses(query: str) -> str:
    """Drop over-constraining meta-goal AND clauses (e.g. ``AND "regulatory networks"``)."""
    clauses = _split_top_level_and(query)
    if len(clauses) <= 1:
        return str(query or "").strip()
    kept = [c for c in clauses if not _is_meta_boolean_clause(c)]
    if not kept:
        return str(query or "").strip()
    return " AND ".join(kept)


def relax_boolean_query(query: str) -> str | None:
    """Relax an over-constrained 3+ clause boolean query by dropping its narrowest trailing AND clause."""
    cleaned = strip_meta_boolean_clauses(query)
    if cleaned != str(query or "").strip():
        return cleaned
    clauses = _split_top_level_and(cleaned)
    if len(clauses) >= 3:
        return " AND ".join(clauses[:-1])
    return None


def keywordize_search_query(text: str) -> str:
    """Turn a translated English question into a plain keyword search.

    PubTator3's free-text search requires (roughly) every word to match, so the
    question scaffolding of a translated CJK query ("How does ... through ... to
    achieve ...?") silently shrinks the result set compared with the keyword
    query an English-speaking user would type. Queries that already use boolean
    operators, quotes or @TYPE tags are returned unchanged.
    """
    q = strip_cjk_glosses(text)
    if not q:
        return ""
    if re.search(r'\b(AND|OR|NOT)\b|"|@[A-Za-z]', q):
        return q
    word = r"A-Za-z0-9\u0370-\u03ff"  # Latin + Greek (TNF-α, IFN-γ)
    tokens = re.findall(rf"[{word}][{word}'\-\+\.]*[{word}+]|[{word}]", q)
    kept: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        # "Resveratrol-mediated" -> "Resveratrol": the modifier is filler, and the
        # hyphenated compound rarely occurs verbatim in abstracts.
        tok = _MODIFIER_SUFFIX.sub("", tok)
        low = tok.lower()
        if low in _SEARCH_FILLER_WORDS:
            continue
        if low in seen:
            continue
        seen.add(low)
        kept.append(tok)
    return " ".join(kept) if kept else q


def is_reasoning_model_name(model: str | None) -> bool:
    """Models whose hidden reasoning tokens share the output-token budget.

    Covers OpenAI GPT-5+/o-series plus common open-weight reasoning models that
    are served through OpenAI-compatible local endpoints (gpt-oss, DeepSeek-R1,
    QwQ, Qwen3, *-thinking / *-reasoner variants).
    """
    m = str(model or "").lower()
    if re.match(r"gpt-[5-9]", m) or re.match(r"o[134](?:\b|-)", m):
        return True
    return any(
        key in m
        for key in ("gpt-oss", "deepseek-r1", "-r1", "qwq", "qwen3", "thinking", "reasoner", "magistral")
    )


def sanitize_error_message(message: str) -> str:
    if not message:
        return "Unknown error"
    # Prevent accidental key leakage from URLs like ...?key=XXXX
    if "key=" in message:
        parts = message.split("key=", 1)
        if len(parts) == 2:
            tail = parts[1]
            for sep in ("&", " ", "\n"):
                if sep in tail:
                    tail = tail.split(sep, 1)[1]
                    return f"{parts[0]}key=***{sep}{tail}"
            return f"{parts[0]}key=***"
    return message


OPENAI_BASE_URL = "https://api.openai.com/v1"
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
NVIDIA_NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"

ANTHROPIC_MODELS = [
    "claude-opus-4-8",
    "claude-sonnet-4-6",
    "claude-haiku-4-5-20251001",
    "claude-3-7-sonnet-20250219",
    "claude-3-5-sonnet-20241022",
    "claude-3-5-haiku-20241022",
    "claude-3-opus-20240229",
]

COMMON_OPENAI_MODELS = {
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4.1",
    "gpt-4.1-mini",
    "gpt-4-turbo",
    "gpt-3.5-turbo",
    "o1",
    "o1-mini",
    "o1-preview",
    "o3",
    "o3-mini",
    "o4-mini",
}


def gemini_api_disabled() -> bool:
    """Return whether all Google/Gemini network initialization is administratively disabled."""
    return os.getenv("DISABLE_GEMINI_API", "").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }


def get_provider_api_key(provider: str | None, explicit_key: str | None = None) -> str | None:
    """Resolve an API key without requiring it to be stored in browser state."""
    if explicit_key:
        return explicit_key
    raw_provider = (provider or "openai").strip().lower()
    if raw_provider == "google":
        if gemini_api_disabled():
            return None
        return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if raw_provider == "openrouter":
        return os.getenv("OPENROUTER_API_KEY")
    if raw_provider == "local":
        return os.getenv("LOCAL_LLM_API_KEY") or "local-dummy-key"
    if raw_provider == "nvidia":
        return os.getenv("NVIDIA_API_KEY")
    if raw_provider == "groq":
        return os.getenv("GROQ_API_KEY")
    if raw_provider == "anthropic":
        return os.getenv("ANTHROPIC_API_KEY")
    key = os.getenv("OPENAI_API_KEY")
    return None if (key or "").strip() == "local-dummy-key" else key


def normalize_model_for_provider(provider: str | None, model: str | None) -> str:
    """
    Normalize provider/model combinations to avoid common misconfiguration errors.
    - OpenAI provider should use bare model IDs (e.g. gpt-4o-mini, not openai/gpt-4o-mini)
    - OpenRouter provider usually expects namespaced IDs; auto-prefix common OpenAI IDs
    """
    raw_provider = (provider or "openai").strip().lower()
    raw_model = (model or "").strip()
    if not raw_model:
        if raw_provider == "openrouter":
            return "openai/gpt-4o-mini"
        if raw_provider == "google":
            return "gemini-1.5-pro"
        return "gpt-4o-mini"

    if raw_provider == "openai":
        if "/" in raw_model:
            # Fix common OpenRouter-style model notation under OpenAI provider.
            return raw_model.rsplit("/", 1)[-1].strip() or "gpt-4o-mini"
        return raw_model

    if raw_provider == "openrouter":
        if "/" not in raw_model and raw_model in COMMON_OPENAI_MODELS:
            return f"openai/{raw_model}"
        return raw_model

    if raw_provider == "anthropic":
        return raw_model or "claude-sonnet-4-6"

    return raw_model


def initialize_llm_client_from_settings(
    client,
    *,
    provider: str | None,
    openai_api_key: str | None = None,
    openai_model: str | None = None,
    openai_custom_model: str | None = None,
    google_api_key: str | None = None,
    google_model: str | None = None,
    google_safety_setting: str | None = None,
    local_base_url: str | None = None,
    local_model: str | None = None,
    openrouter_api_key: str | None = None,
    openrouter_model: str | None = None,
    openrouter_custom_model: str | None = None,
    nvidia_api_key: str | None = None,
    nvidia_nim_base_url: str | None = None,
    nvidia_model: str | None = None,
    groq_api_key: str | None = None,
    groq_model: str | None = None,
    groq_custom_model: str | None = None,
    anthropic_api_key: str | None = None,
    anthropic_model: str | None = None,
    anthropic_custom_model: str | None = None,
):
    """Initialize an LLMClient from the Advanced Settings UI state.

    Dash callbacks run in different contexts, so keeping provider dispatch in
    one place prevents the UI from saying one provider while a callback uses
    another.
    """
    selected = (provider or "openai").strip().lower()
    if selected == "openai":
        model = (
            openai_custom_model.strip()
            if openai_model == "custom" and openai_custom_model
            else openai_model
        ) or "gpt-4o-mini"
        client.initialize_client(
            provider="openai",
            api_key=openai_api_key,
            model=model,
            base_url=OPENAI_BASE_URL,
        )
    elif selected == "google":
        client.initialize_client(
            provider="google",
            api_key=google_api_key,
            model=google_model or "gemini-1.5-pro",
            base_url=GEMINI_OPENAI_BASE_URL,
            safety_setting=google_safety_setting or "medium",
        )
    elif selected == "openrouter":
        model = (
            openrouter_custom_model.strip()
            if openrouter_model == "custom" and openrouter_custom_model
            else openrouter_model
        ) or "openai/gpt-4o-mini"
        client.initialize_client(
            provider="openrouter",
            api_key=openrouter_api_key,
            model=model,
            base_url=OPENROUTER_BASE_URL,
        )
    elif selected == "nvidia":
        client.initialize_client(
            provider="nvidia",
            api_key=nvidia_api_key,
            model=nvidia_model or "meta/llama-3.1-70b-instruct",
            base_url=(nvidia_nim_base_url or NVIDIA_NIM_BASE_URL).rstrip("/"),
        )
    elif selected == "groq":
        model = (
            groq_custom_model.strip()
            if groq_model == "custom" and groq_custom_model
            else groq_model
        ) or "llama3-70b-8192"
        client.initialize_client(
            provider="groq",
            api_key=groq_api_key,
            model=model,
            base_url=GROQ_BASE_URL,
        )
    elif selected == "anthropic":
        model = (
            anthropic_custom_model.strip()
            if anthropic_model == "custom" and anthropic_custom_model
            else anthropic_model
        ) or "claude-sonnet-4-6"
        client.initialize_client(
            provider="anthropic",
            api_key=anthropic_api_key,
            model=model,
            base_url=ANTHROPIC_BASE_URL,
        )
    else:
        client.initialize_client(
            provider="local",
            api_key="local-dummy-key",
            base_url=local_base_url or "http://localhost:11434/v1",
            model=local_model,
        )
    return client


class LLMClient:
    def __init__(self):
        self.provider = os.getenv("LLM_PROVIDER", "openai")
        self.api_key = None
        self.base_url = os.getenv("OPENAI_BASE_URL")
        self.model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.embedding_model = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")
        self.safety_setting = os.getenv("GOOGLE_SAFETY_SETTING", "medium")
        self.client = None
        self.anthropic_client = None
        self.last_completion_usage: dict[str, int] = {}
        self.last_completion_finish_reason = ""
        self._last_length_retried = False
        self.completion_usage_totals: dict[str, int] = {}
        # Set by translate_to_english(): "ok" (LLM call completed, whether or not
        # it changed the text), "unavailable" (no client configured), or "error"
        # (the call raised). Lets callers distinguish "already English" from a
        # silent fallback to the untranslated original -- see translate_to_english.
        self.last_translation_status = "ok"

        # Provider-specific env resolution (with legacy fallbacks).
        if self.provider == "google":
            self.api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
            self.base_url = self.base_url or GEMINI_OPENAI_BASE_URL
            self.model = os.getenv("GOOGLE_MODEL", self.model)
            self.embedding_model = os.getenv("GOOGLE_EMBEDDING_MODEL", self.embedding_model)
        elif self.provider == "openrouter":
            self.api_key = os.getenv("OPENROUTER_API_KEY")
            self.base_url = self.base_url or OPENROUTER_BASE_URL
            self.model = os.getenv("OPENROUTER_MODEL", self.model)
        elif self.provider == "local":
            self.api_key = os.getenv("LOCAL_LLM_API_KEY") or "local-dummy-key"
            self.base_url = (
                os.getenv("LOCAL_LLM_BASE_URL")
                or self.base_url
                or "http://localhost:11434/v1"
            )
            self.model = os.getenv("LOCAL_LLM_MODEL", self.model)
            self.embedding_model = os.getenv("LOCAL_EMBEDDING_MODEL", self.embedding_model)
        elif self.provider == "nvidia":
            self.api_key = os.getenv("NVIDIA_API_KEY")
            self.base_url = os.getenv("NVIDIA_NIM_BASE_URL") or NVIDIA_NIM_BASE_URL
            self.model = os.getenv("NVIDIA_NIM_MODEL", self.model)
        elif self.provider == "groq":
            self.api_key = os.getenv("GROQ_API_KEY")
            self.base_url = os.getenv("GROQ_BASE_URL") or GROQ_BASE_URL
            self.model = os.getenv("GROQ_MODEL", self.model)
        elif self.provider == "anthropic":
            self.api_key = os.getenv("ANTHROPIC_API_KEY")
            self.base_url = ANTHROPIC_BASE_URL
            self.model = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        else:
            key = os.getenv("OPENAI_API_KEY")
            self.api_key = None if (key or "").strip() == "local-dummy-key" else key
            self.base_url = self.base_url or OPENAI_BASE_URL
        self.model = normalize_model_for_provider(self.provider, self.model)

        # Initialize client if key/base_url configuration is usable.
        if self.provider == "local":
            if self.base_url:
                self.initialize_client()
                logger.info(
                    f"Local LLM Client auto-initialized from environment: {self.base_url} with model: {self.model}"
                )
            else:
                logger.info("LLM Client not auto-initialized: local base URL missing")
        elif self.api_key:
            self.initialize_client()
            logger.info(
                f"LLM Client auto-initialized from environment with provider: {self.provider}, model: {self.model}, embedding: {self.embedding_model}"
            )
        else:
            logger.info("LLM Client not auto-initialized: No valid API key in environment")

    def initialize_client(
        self,
        api_key=None,
        base_url=None,
        model=None,
        embedding_model=None,
        provider=None,
        safety_setting=None,
    ):
        if provider:
            previous_provider = self.provider
            self.provider = provider
            # Switching providers must also switch the endpoint unless the
            # caller explicitly supplied one.  Reusing Anthropic's URL for an
            # OpenAI client (or vice versa) yields misleading 404 responses.
            if base_url is None and self.provider != previous_provider:
                provider_defaults = {
                    "openai": OPENAI_BASE_URL,
                    "google": GEMINI_OPENAI_BASE_URL,
                    "openrouter": OPENROUTER_BASE_URL,
                    "nvidia": NVIDIA_NIM_BASE_URL,
                    "groq": GROQ_BASE_URL,
                    "anthropic": ANTHROPIC_BASE_URL,
                }
                self.base_url = provider_defaults.get(self.provider, self.base_url)
            # Switching providers without an explicit model must not leave a
            # stale model name from the previous provider (e.g. a local Ollama
            # tag) attached to the new one -- that silently sends garbage model
            # IDs to the new provider's API instead of failing at config time.
            if model is None and self.provider != previous_provider:
                model_env_defaults = {
                    "openai": ("OPENAI_MODEL", "gpt-4o-mini"),
                    "google": ("GOOGLE_MODEL", "gemini-1.5-pro"),
                    "openrouter": ("OPENROUTER_MODEL", "openai/gpt-4o-mini"),
                    "local": ("LOCAL_LLM_MODEL", "gpt-4o-mini"),
                    "nvidia": ("NVIDIA_NIM_MODEL", "gpt-4o-mini"),
                    "groq": ("GROQ_MODEL", "gpt-4o-mini"),
                    "anthropic": ("ANTHROPIC_MODEL", "claude-sonnet-4-6"),
                }
                env_key, fallback = model_env_defaults.get(
                    self.provider, ("OPENAI_MODEL", "gpt-4o-mini")
                )
                self.model = os.getenv(env_key, fallback)
        if self.provider == "google" and gemini_api_disabled():
            raise RuntimeError(
                "Google/Gemini API is temporarily disabled by DISABLE_GEMINI_API. "
                "Use provider='local' (for example medgemma:27b) instead."
            )
        self.api_key = get_provider_api_key(self.provider, api_key)
        if base_url:
            self.base_url = base_url
        if self.provider == "local" and self.base_url:
            raw_url = self.base_url.strip().rstrip("/")
            if raw_url and not raw_url.endswith("/v1"):
                self.base_url = f"{raw_url}/v1"
            elif not raw_url:
                self.base_url = "http://localhost:11434/v1"
        if model:
            self.model = model
        if embedding_model:
            self.embedding_model = embedding_model
        elif provider:
            # Dynamically set a default embedding model for the new provider
            if self.provider == "google":
                self.embedding_model = "text-embedding-004"
            elif self.provider == "local":
                self.embedding_model = "nomic-embed-text"
            elif self.provider == "nvidia":
                self.embedding_model = "nvidia/embeddings-nv-embed-qa-4"
            else:
                self.embedding_model = "text-embedding-3-small"
        if safety_setting:
            self.safety_setting = safety_setting
        self.model = normalize_model_for_provider(self.provider, self.model)

        if self.api_key:
            if self.provider == "anthropic":
                if not HAS_ANTHROPIC:
                    logger.error(
                        "anthropic package not installed. Run: pip install 'anthropic>=0.26.0'"
                    )
                    self.anthropic_client = None
                    self.client = None
                else:
                    self.anthropic_client = _anthropic.Anthropic(api_key=self.api_key)
                    self.client = None
                    logger.info(f"Anthropic Client initialized with model: {self.model}")
            else:
                self.anthropic_client = None
                # OpenRouter headers (optional but recommended for rate limiting/diagnostics)
                extra_headers = {}
                if self.provider == "openrouter":
                    extra_headers = {
                        "HTTP-Referer": "https://github.com/NetMedEx/NetMedEx",
                        "X-Title": "NetMedEx",
                    }
                self.client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    default_headers=extra_headers,
                    max_retries=0 if self.provider == "local" else 2,
                )
                logger.info(
                    f"LLM Client initialized with provider: {self.provider}, model: {self.model}, embedding: {self.embedding_model}"
                )
        else:
            self.client = None
            self.anthropic_client = None
            logger.warning("LLM Client not initialized: No API Key provided")

    def test_connection(self) -> tuple[bool, str]:
        if self.provider == "anthropic":
            if not self.anthropic_client:
                return False, "Anthropic client not initialized"
            try:
                models = self.anthropic_client.models.list()
                model_ids = [m.id for m in models.data]
                if self.model not in model_ids and model_ids:
                    return (
                        False,
                        f"Model '{self.model}' not found. Available: {', '.join(model_ids[:5])}",
                    )
                return True, "Connection successful"
            except Exception as e:
                logger.error(f"Anthropic connection test failed: {sanitize_error_message(str(e))}")
                return False, str(e)
        if not self.client:
            return False, "Client not initialized"
        try:
            models_list = self.client.models.list()
            available_models = [m.id for m in models_list.data]

            # Check primary model
            if self.provider == "google":
                # Gemini model IDs can include suffixes like "-latest".
                has_google_model = any(self.model in m for m in available_models)
                if not has_google_model:
                    return False, f"Model '{self.model}' not found on Gemini endpoint."
            elif self.provider == "nvidia":
                # NIM namespaced IDs (e.g. meta/llama-3.1-70b-instruct) may appear
                # with or without the namespace prefix depending on deployment type.
                short_name = self.model.rsplit("/", 1)[-1]
                has_nim_model = not available_models or any(
                    self.model == m or short_name in m for m in available_models
                )
                if not has_nim_model:
                    return False, f"Model '{self.model}' not found on NIM endpoint."
            elif self.model not in available_models:
                return False, f"Model '{self.model}' not found on server. Please pull it first."

            return True, "Connection successful"
        except Exception as e:
            logger.error(f"Connection test failed: {sanitize_error_message(str(e))}")
            return False, str(e)

    def is_available(self) -> bool:
        """Return True when an underlying OpenAI-compatible or Anthropic client is ready."""
        return bool(self.client or self.anthropic_client)

    def update_api_key(self, api_key):
        self.initialize_client(api_key=api_key)

    def _anthropic_chat_completion(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        timeout: float = 180.0,
    ) -> str:
        """Route a completion request to the Anthropic messages API."""
        system_parts = []
        anthropic_messages = []
        for msg in messages:
            if msg.get("role") == "system":
                system_parts.append(msg.get("content", ""))
            else:
                anthropic_messages.append({"role": msg["role"], "content": msg.get("content", "")})
        if not anthropic_messages:
            anthropic_messages = [{"role": "user", "content": "\n\n".join(system_parts)}]
            system_parts = []
        kwargs = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": anthropic_messages,
            "temperature": min(max(float(temperature), 0.0), 1.0),
            "timeout": timeout,
        }
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)
        try:
            response = self.anthropic_client.messages.create(**kwargs)
        except Exception as e:
            err_str = str(e)
            logger.error(f"Anthropic API error: {err_str}")
            # Some models (e.g. claude-opus-4-8 extended thinking) deprecate temperature.
            if "temperature" in err_str.lower() and "deprecated" in err_str.lower():
                kwargs.pop("temperature", None)
                response = self.anthropic_client.messages.create(**kwargs)
            else:
                raise
        usage = getattr(response, "usage", None)
        usage_record = {
            "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
            "cache_creation_input_tokens": int(
                getattr(usage, "cache_creation_input_tokens", 0) or 0
            ),
            "cache_read_input_tokens": int(getattr(usage, "cache_read_input_tokens", 0) or 0),
        }
        usage_record["total_tokens"] = (
            usage_record["input_tokens"]
            + usage_record["output_tokens"]
        )
        self._record_completion_usage(usage_record)
        stop_reason = getattr(response, "stop_reason", "unknown")
        self.last_completion_finish_reason = str(stop_reason or "")
        if stop_reason == "max_tokens":
            logger.warning(
                f"Anthropic response truncated by max_tokens={kwargs.get('max_tokens')}. "
                "Consider increasing max_tokens for this call."
            )
        else:
            logger.debug(f"Anthropic response stop_reason={stop_reason}")
        # Models with (adaptive) thinking put a thinking block before the text block.
        return "".join(
            getattr(block, "text", "") or ""
            for block in (response.content or [])
            if getattr(block, "type", "") == "text"
        ).strip()

    def chat_completion_text(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 200,
        timeout: float = 180.0,
        response_format: dict | None = None,
    ) -> str:
        """
        Unified chat completion helper.
        - All providers (OpenAI, Google/Gemini, and local LLMs) now use the OpenAI SDK
          via the initialized client for consistency and correct URL/header handling.
        - Anthropic uses the native anthropic SDK via _anthropic_chat_completion.
        """
        if not self.api_key:
            raise ValueError("LLM API key is not configured")

        if self.provider == "anthropic":
            if not self.anthropic_client:
                raise ValueError("Anthropic client not initialized")
            return self._anthropic_chat_completion(
                messages, temperature, max_tokens, timeout=timeout
            )

        if not self.client:
            raise ValueError("LLM client not initialized")

        # Use max_completion_tokens and fixed temperature for newer/restricted models
        limit_param = "max_tokens"
        actual_temp = temperature

        model_lower = str(self.model).lower()
        # Reasoning and GPT-5+ family models use max_completion_tokens and may
        # restrict sampling parameters to their defaults.
        # gpt-4o, gpt-4o-mini, and most others support standard temperature (0-2).
        is_reasoning_model = is_reasoning_model_name(self.model)
        is_o_series = bool(re.match(r"o[134](?:\b|-)", model_lower)) or any(
            m in model_lower for m in ["o1", "o3", "o4"]
        )
        is_gpt5_model = bool(re.match(r"gpt-[5-9]", model_lower))
        is_mini_nano = any(m in model_lower for m in ["nano", "mini"])

        if (is_o_series or is_gpt5_model) and self.provider not in ["openrouter", "local"]:
            limit_param = "max_completion_tokens"
            actual_temp = 1.0
        elif is_mini_nano or "gpt-4o" in model_lower or (is_reasoning_model and self.provider == "openai"):
            # Note: Some OpenRouter/Local providers might not support max_completion_tokens
            # We prefer max_tokens for OpenRouter/Local for better compatibility.
            if self.provider in ["openrouter", "local"]:
                limit_param = "max_tokens"
            else:
                limit_param = "max_completion_tokens"
            # Support lower temperature for these models
            actual_temp = temperature

        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": actual_temp,
            "timeout": timeout,
        }
        kwargs[limit_param] = max_tokens

        if response_format:
            kwargs["response_format"] = response_format

        # GPT-5+-family models reason before answering and the reasoning tokens
        # count against the same output limit. NETMEDEX_REASONING_EFFORT (none /
        # minimal / low / medium / high) sets the effort for every call -- chat,
        # semantic extraction, translation; unset keeps the provider default.
        reasoning_effort = os.getenv("NETMEDEX_REASONING_EFFORT", "").strip().lower()
        if reasoning_effort and is_gpt5_model and self.provider == "openai":
            kwargs["reasoning_effort"] = reasoning_effort

        self._last_length_retried = False
        response = self.client.chat.completions.create(**kwargs)
        usage = getattr(response, "usage", None)
        self._record_completion_usage({
            "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
            "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
        })
        choice = response.choices[0]
        self.last_completion_finish_reason = str(
            getattr(choice, "finish_reason", "") or ""
        )
        content = choice.message.content
        # Any model (incl. local gpt-oss / R1-style reasoners) that hits the limit
        # before emitting visible text gets one bounded retry instead of returning "".
        if (
            not str(content or "").strip()
            and self.last_completion_finish_reason == "length"
        ):
            retry_tokens = min(max(max_tokens * 2, 4096), 16384)
            logger.warning(
                "Reasoning model %s exhausted %s=%d on reasoning tokens; retrying with %d",
                self.model,
                limit_param,
                max_tokens,
                retry_tokens,
            )
            self._last_length_retried = True
            kwargs[limit_param] = retry_tokens
            response = self.client.chat.completions.create(**kwargs)
            usage = getattr(response, "usage", None)
            self._record_completion_usage({
                "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
            })
            choice = response.choices[0]
            self.last_completion_finish_reason = str(
                getattr(choice, "finish_reason", "") or ""
            )
            content = choice.message.content
        if content is None:
            return ""
        return str(content).strip()

    def _record_completion_usage(self, usage: dict[str, int]) -> None:
        """Record the last call and accumulate provider-reported chat token usage."""
        self.last_completion_usage = dict(usage)
        for field, value in usage.items():
            self.completion_usage_totals[field] = (
                self.completion_usage_totals.get(field, 0) + int(value)
            )

    def get_embeddings(self, texts: list[str], timeout: float = 60.0) -> list[list[float]]:
        """
        Fetch embeddings for a list of texts using the configured provider and embedding model.
        """
        if not self.api_key:
            raise ValueError("LLM API key is not configured")

        if self.provider == "anthropic":
            raise ValueError(
                "Anthropic does not provide a native embeddings API. Use a different provider for KG Normalization."
            )

        if not self.client:
            raise ValueError("LLM client not initialized")

        if not texts:
            return []

        # Batch inputs to avoid token/size limits (OpenAI limit is 2048 per request)
        batch_size = 128
        embeddings = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            response = self.client.embeddings.create(
                input=batch,
                model=self.embedding_model,
                timeout=timeout,
            )
            embeddings.extend([item.embedding for item in response.data])

        return embeddings

    def translate_to_english(self, text: str) -> str:
        """
        Translates text to English unconditionally.
        Keeps original formatting / text if already in English or translation fails.

        Sets `self.last_translation_status` so callers can tell a real no-op
        ("ok", the LLM call ran and the text was already English) apart from a
        silent fallback to the untranslated original ("unavailable" / "error").
        Without this, a translation outage is indistinguishable from "nothing to
        translate" -- retrieval quietly runs on the untranslated query, which
        measurably degrades retrieval quality for non-English sessions (see
        chat.py's English Intermediary, which is the only caller that currently
        checks this).
        """
        if not self.client and not self.anthropic_client:
            self.last_translation_status = "unavailable"
            logger.warning(
                "translate_to_english called with no LLM client configured; "
                "returning the original text unmodified. If this text is not "
                "already English, retrieval will run on the untranslated query."
            )
            return text

        system_prompt = (
            "You are a professional all-around expert in biomedical literature, specializing in finding information and precise translation. "
            "Your task is to translate and restructure the user's query into precise English for scientific search. "
            "If the query is already in English, return it exactly as is. "
            "Optimize the terminology for biomedical databases (e.g., use 'Neoplasms' or 'Cancer' appropriately). "
            "Do NOT add any explanations, boolean operators (AND/OR), or quotes unless they were in the original. "
            "Just return the translated and restructured English text."
        )

        try:
            is_reasoning = is_reasoning_model_name(self.model)
            translated = self.chat_completion_text(
                messages=[
                    {
                        "role": "user",
                        "content": f"{system_prompt}\n\nTask: Translate the following text to English.\nText: {text}",
                    },
                ],
                temperature=0.0,
                max_tokens=1500 if is_reasoning else 200,
                timeout=60.0,
            )
            self.last_translation_status = "ok"
            return translated
        except Exception as e:
            self.last_translation_status = "error"
            logger.error(f"LLM Error during query translation to English: {sanitize_error_message(str(e))}")
            return text

    def translate_search_query_to_english(self, text: str) -> str:
        """Translate a non-English (e.g. CJK) literature-search query into English keywords.

        Unlike translate_to_english() (a faithful sentence translation used by
        Chat), this targets PubTator3 free-text search, where every extra word
        narrows the result set. It therefore
          * keeps English terms the user already typed verbatim
            ("Resveratrol（白藜蘆醇）" -> "Resveratrol"),
          * drops question words and connectives, and
          * never returns CJK text: a failed, empty or still-CJK translation falls
            back to the English terms already present in the query.
        Returns "" only when the query has no usable English content at all.
        """
        fallback = keywordize_search_query(strip_cjk_glosses(text))
        if not contains_cjk(text):
            return keywordize_search_query(text) or text
        if not self.client and not self.anthropic_client:
            self.last_translation_status = "unavailable"
            return fallback

        prompt = (
            "Translate this biomedical literature-search request into English search keywords "
            "for PubMed/PubTator3.\n"
            "Rules:\n"
            "1. Keep every English term the user already wrote exactly as written "
            "(e.g. 'Resveratrol（白藜蘆醇）' or 'Resveratrol（レスベラトロール）' -> 'Resveratrol'); drop the bracketed translation.\n"
            "2. Translate the remaining core concepts into standard English biomedical terms "
            "(disease, chemical/drug, gene/miRNA, organism). Do not add synonyms or new concepts.\n"
            "3. Drop question words, connectives, and generic nouns (how, does, through, via, "
            "role, effect, function, symptom, mechanism, pathway, activity, level, expression).\n"
            "4. Keep at most 2-3 of the most specific biological entities so PubTator3 free-text "
            "search (implicit AND) does not over-constrain and return too few articles.\n"
            "5. Output ONE line of space-separated keywords: no boolean operators, no quotes, "
            "no explanation.\n"
            "Example (Chinese): 淫羊藿苷 (Icariin) 如何透過 miR-21 調控成骨細胞分化？ -> "
            "Icariin miR-21 osteoblast\n"
            "Example (Japanese): アルツハイマー病におけるレスベラトロールの神経炎症への効果は？ -> "
            "Resveratrol Alzheimer's disease neuroinflammation\n\n"
            f"Query: {text}"
        )
        try:
            translated = self.chat_completion_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=1500 if is_reasoning_model_name(self.model) else 200,
            )
        except Exception as e:
            self.last_translation_status = "error"
            logger.error(
                "LLM Error during search-query translation: %s", sanitize_error_message(str(e))
            )
            return fallback

        keywords = keywordize_search_query(translated or "")
        if not keywords or contains_cjk(translated or ""):
            # Empty/truncated output (e.g. a reasoning model that spent its budget)
            # or a partial translation: never send CJK text to PubTator3.
            self.last_translation_status = "error"
            logger.warning(
                "Search-query translation unusable (%r); using English terms from the query: %r",
                translated,
                fallback,
            )
            # Partial translation: keep what was translated plus the user's own English terms.
            return keywordize_search_query(f"{keywords} {fallback}") or fallback
        self.last_translation_status = "ok"
        return keywords

    def infer_search_query_from_articles(
        self, titles: list[str], top_entities: list[str], max_titles: int = 40
    ) -> str:
        """Infer the literature query that most likely retrieved an uploaded set of
        articles (PubTator file without a recorded query). Returns "" when no LLM
        is configured or the reply is unusable; the caller labels the result as
        inferred, for reference only."""
        if not self.client and not self.anthropic_client:
            return ""
        titles = [str(t).strip() for t in titles if str(t).strip()][:max_titles]
        if not titles and not top_entities:
            return ""
        prompt = (
            "These biomedical articles were retrieved together by one PubMed/PubTator3 "
            "literature search. Infer the search query that most likely produced this set.\n\n"
            "Most frequent entities: " + ", ".join(top_entities[:15]) + "\n\n"
            "Article titles:\n" + "\n".join(f"- {t}" for t in titles) + "\n\n"
            "Reply with the query only, on one line: 2-6 English key concepts joined with "
            'AND / OR, multi-word terms in double quotes (e.g. "hypoxia" AND "neuroinflammation"). '
            "No explanation."
        )
        try:
            reply = self.chat_completion_text(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=1500 if is_reasoning_model_name(self.model) else 120,
            )
        except Exception as exc:
            logger.warning("Query inference from articles failed: %s", exc)
            return ""
        line = next((ln.strip() for ln in (reply or "").splitlines() if ln.strip()), "")
        line = line.strip("`").removeprefix("Query:").removeprefix("query:").strip()
        if not line or contains_cjk(line) or len(line) > 300:
            return ""
        return line

    def translate_query_to_boolean(self, natural_query: str) -> str:
        """
        Translates a natural language query into a PubTator3 boolean query key.
        """
        if not self.client and not self.anthropic_client:
            return natural_query  # Fallback if no client

        system_prompt = (
            "You are a professional all-around expert in biomedical literature, specializing in finding information and optimizing search queries. "
            "Your task is to translate, restructure, and optimize natural language queries into optimized boolean queries for PubTator3. "
            "PubTator3 supports entity types like @GENE, @DISEASE, @CHEMICAL, @SPECIES, etc., but also standard text search. "
            'Use standard boolean operators: AND, OR, NOT. Use quotes for exact phrases representing established names (e.g., "Helicobacter pylori"). '
            "IMPORTANT: If the user's query is in a language other than English (e.g., Traditional Chinese, Japanese, Korean), "
            "you MUST first translate and restructure the concepts into scientifically accurate English before building the boolean query. "
            "If the user's query is very broad (e.g., just 'Cancer', 'Gene', 'Protein'), you MUST add specific constraints "
            "to prevent API timeout errors (HTTP 502). "
            "CRITICAL: Do NOT use specific field tags like [Title/Abstract], [Title], [Author], etc. "
            "These tags often cause internal server errors (HTTP 500) in the PubTator3 API. "
            "Just use keywords, entity tags, and boolean operators. "
            "QUERY SIMPLICITY RULE: Extract at most 2-3 of the most specific biological entities (organism, gene, disease, chemical). "
            "Do NOT include every concept from the sentence — generic analysis-goal terms like 'regulatory network', 'regulatory networks', 'control network', 'signaling', 'pathway', 'mechanism', 'effects', 'modulate', 'regulation' MUST be omitted (NEVER add AND \"regulatory networks\" or AND \"mechanism\"!). "
            "A query with too many AND conditions returns zero results. Prefer a focused query over an exhaustive one. "
            "OR EXPANSION RULE: When adding a secondary concept, use OR to include common synonyms rather than a single exact phrase. "
            'For example, instead of AND "inflammatory regulation", write AND ("inflammation" OR "anti-inflammatory" OR "immune response"). '
            'PHRASE QUOTING AVOIDANCE RULE: Do NOT wrap multi-word biological processes, functions, mechanisms, or modifier-qualified / drug-resistant disease phrases (e.g. "osteoblast differentiation", "cell division", "gene regulation", "sorafenib-resistant hepatocellular carcinoma", "cisplatin-resistant lung cancer") in quotes, as this over-constrains PubTator3 query matching and results in zero matches. Split drug/modifier + disease phrases into separate quoted terms (e.g., NEVER write "sorafenib-resistant hepatocellular carcinoma"; write ("sorafenib" AND "hepatocellular carcinoma")). Never include preposition or connective words like "via", "through", "by", "with", "against", "and" inside quoted search phrases (e.g., NEVER write "osteogenesis via mir21"; write ("osteogenesis" AND "mir21") or ("osteoblast" AND "miR-21")). Instead, simplify them to the core entity nouns connected by AND or expanded with OR. '
            'MULTI-DISEASE RULE: When the query asks about two or more distinct diseases or clinical conditions (e.g. "acute liver failure (ALF) and sorafenib-resistant hepatocellular carcinoma (SR-HCC)"), combine the distinct diseases with OR rather than AND — e.g. ("Acute Liver Failure" OR ("sorafenib" AND "hepatocellular carcinoma")) — because individual PubMed articles rarely study two distinct diseases in the same abstract. '
            "RARE ENTITY RULE: If the query contains a highly specific entity (e.g., a rare microorganism species, uncommon gene), "
            "that entity name alone is often sufficient — adding secondary AND constraints may discard most relevant papers. "
            "In that case, return just the specific entity name without any AND conditions. "
            "NAMED BIOLOGICAL FAMILY RULE: The QUERY SIMPLICITY RULE above is for truly generic "
            "mechanism words ('signaling', 'pathway', 'regulation') — it must NOT be used to drop a "
            "named biological family the query explicitly mentions, even when that family is itself "
            "a generic-sounding category rather than one specific instance. This covers: "
            "non-coding RNAs (miRNA, microRNA, lncRNA, circRNA, piRNA, siRNA), "
            "cytokine/interleukin/chemokine families (interleukin, IL, chemokine, cytokine), "
            "and other narrow, well-known biological families (Toll-like receptor/TLR, matrix "
            "metalloproteinase/MMP, monoclonal antibody, kinase inhibitor, statin). "
            "Always include the family as an explicit text term group — "
            'e.g. ("miRNA" OR "microRNA" OR "microRNAs"), ("interleukin" OR "IL"), '
            '("lncRNA" OR "long non-coding RNA"), ("chemokine" OR "chemokines"). '
            "CRITICAL: Do NOT put broad entity-type tags (@GENE OR, @CHEMICAL OR, @DISEASE OR) inside "
            'the same OR-group as a specific biological or chemical family (NEVER write (@GENE OR "miRNA"), '
            '(@GENE OR "lncRNA"), (@CHEMICAL OR "statin"), or (@CHEMICAL OR "polyphenol") unless the user '
            "explicitly asks for BOTH the broad category AND the specific family) — broad tags match almost "
            "every biomedical paper and completely dilute the family filter. Do NOT replace the family term "
            "with @GENE or @CHEMICAL alone. "
            "TRADITIONAL CHINESE MEDICINE RULE: For Chinese herbal medicine / traditional Chinese medicine (中草藥, 中藥, 中醫) "
            'use Chinese-specific terms: ("traditional Chinese medicine" OR "Chinese herbal medicine" OR "Chinese herb" OR "Chinese herbs"). '
            'Do NOT use generic herbal phrases such as "herbal compounds", "herbal medicine" or "herbal extract" for Chinese-only queries. '
            "KAMPO / JAPANESE HERBAL MEDICINE RULE: For Kampo / crude drugs (漢方, 漢方薬, 生薬, 生薬由来成分), "
            'use ("Kampo" OR "Kampo medicine" OR "traditional Japanese medicine" OR "herbal medicine" OR "medicinal plants" OR "phytochemicals"). '
            'NEVER invent literal unnatural phrases like "herbal-derived components". '
            "WORD FORM RULE: PubTator3 does not stem words, so a noun does not match its adjective form. For neurodegeneration "
            '(神經退化) always write (neurodegeneration OR "neurodegenerative disease" OR "neurodegenerative diseases"). '
            'For dementia symptoms (失智症狀, 認知退化) include "cognitive impairment" next to dementia. '
            "Examples: "
            "'骨質疏鬆的基因' -> '\"Osteoporosis\" AND @GENE' "
            "'Lung cancer genes' -> '\"Lung Neoplasms\" AND @GENE' "
            "'胃癌與幽門螺旋桿菌的關係' -> '\"Stomach Neoplasms\" AND \"Helicobacter pylori\"' "
            '\'淫羊藿苷 (Icariin) 如何調控成骨細胞分化？\' -> \'"Icariin" AND ("osteoblast" OR "osteogenesis")\' '
            '\'How Icariin can regulate osteogenesis via mir21 and Pten\' -> \'"Icariin" AND "osteogenesis" AND "mir21" AND "Pten"\' '
            '\'How does Icariin regulate osteoblast differentiation?\' -> \'"Icariin" AND ("osteoblast" OR "osteogenesis")\' '
            '\'大腸直腸癌相關的菌相及其調控基因、miRNA\' -> \'"Colorectal Neoplasms" AND ("microbiota" OR "gut microbiome") AND (@GENE OR "miRNA" OR "microRNA")\' '
            '\'How does resveratrol regulate neuroinflammation via an interleukin?\' -> \'"Resveratrol" AND "neuroinflammation" AND ("interleukin" OR "IL")\' '
            '\'Curcumin regulates apoptosis via lncRNA in breast cancer\' -> \'"Curcumin" AND "apoptosis" AND ("breast cancer" OR "breast neoplasms") AND ("lncRNA" OR "long non-coding RNA")\' '
            '\'レスベラトロールは、どのように microRNA を介して神経炎症を制御し、アルツハイマー病における神経保護作用を発揮するのでしょうか？\' -> \'"Resveratrol" AND ("Alzheimer\\\'s disease" OR "Alzheimer disease") AND ("miRNA" OR "microRNA" OR "microRNAs")\' '
            '\'Anaerostipes hadrus inflammatory regulation\' -> \'"Anaerostipes hadrus" AND ("inflammation" OR "butyrate" OR "gut microbiota")\' '
            "'pathway linking Anaerostipes hadrus to inflammation' -> '\"Anaerostipes hadrus\"' "
            "'アルツハイマー病におけるレスベラトロールの神経炎症への効果' -> '\"Resveratrol\" AND \"Alzheimer\\'s disease\" AND (\"neuroinflammation\" OR \"inflammation\")' "
            "'알츠하이머병에서 레스베라트롤의 신경염증 조절 기능' -> '\"Resveratrol\" AND \"Alzheimer\\'s disease\" AND (\"neuroinflammation\" OR \"inflammation\")' "
            "'covid 19 treatment with aspirin' -> '\"COVID-19\" AND \"Aspirin\"' "
            '\'中草藥衍生物對神經退化或是失智等症狀的效果\' -> \'("traditional Chinese medicine" OR "Chinese herbal medicine" OR "Chinese herb" OR "Chinese herbs") AND ("Alzheimer\\\'s disease" OR dementia OR "cognitive impairment" OR neurodegeneration OR "neurodegenerative disease" OR "neurodegenerative diseases")\' '
            '\'神経変性や認知症などの症状に対する漢方薬・生薬由来成分の効果と、それに関連する制御ネットワークとは？\' -> \'("Kampo" OR "Kampo medicine" OR "traditional Japanese medicine" OR "herbal medicine" OR "medicinal plants") AND ("Alzheimer\\\'s disease" OR dementia OR "cognitive impairment" OR neurodegeneration OR "neurodegenerative disease" OR "neurodegenerative diseases")\' '
            '\'人參皂苷對帕金森氏症的神經保護機制\' -> \'("ginsenoside" OR "ginsenosides") AND ("Parkinson\\\'s disease" OR "Parkinson disease")\' '
            "Return ONLY the English boolean query string. Do not include explanations, quotes around the result, or markdown blocks."
        )

        def _clean_boolean_query(text: str) -> str:
            import re

            boolean_query = text or ""
            # Normalize smart/curly quotes to standard ASCII quotes
            boolean_query = (
                boolean_query.replace("“", '"')
                .replace("”", '"')
                .replace("‘", "'")
                .replace("’", "'")
            )

            code_match = re.search(r"```(?:[a-zA-Z]*)?\s*([\s\S]*?)\s*```", boolean_query)
            if code_match:
                boolean_query = code_match.group(1).strip()

            boolean_query = re.sub(
                r"^(Query|Boolean|Result|Output):\s*", "", boolean_query, flags=re.IGNORECASE
            )
            boolean_query = (
                boolean_query.replace("**", "").replace("__", "").replace("`", "").strip()
            )
            boolean_query = re.sub(r"\s+", " ", boolean_query).strip()

            # If it looks like a sentence, try to extract a quoted boolean candidate.
            # Use word-boundary checks to avoid false positives like "OR" in "COLORECTAL".
            if len(boolean_query.split()) > 10 and '"' in boolean_query:
                quoted = re.findall(r'"([^"]*)"', boolean_query)
                for q in quoted:
                    has_op = (
                        re.search(r"\b(AND|OR|NOT)\b", q, re.IGNORECASE) is not None or "@" in q
                    )
                    if has_op:
                        boolean_query = q
                        break

            # Strip one pair of outer quotes only when the whole output is quoted.
            if (
                boolean_query.startswith('"')
                and boolean_query.endswith('"')
                and boolean_query.count('"') == 2
            ):
                boolean_query = boolean_query[1:-1]

            # Decompose over-constrained modifier-qualified quoted phrases such as
            # "sorafenib-resistant hepatocellular carcinoma" -> ("sorafenib" AND "hepatocellular carcinoma")
            boolean_query = re.sub(
                r'"([A-Za-z0-9]{3,})(?:-|\s+)(?:resistant|insensitive|refractory|tolerant|induced|associated|related|mediated|dependent|driven)\s+([^"]+)"',
                r'("\1" AND "\2")',
                boolean_query,
                flags=re.IGNORECASE,
            )
            boolean_query = strip_meta_boolean_clauses(boolean_query)
            return boolean_query.strip()

        def _is_valid_boolean_query(text: str) -> bool:
            import re

            if not text or not isinstance(text, str):
                return False
            q = text.strip()
            if not q:
                return False
            if q.count('"') % 2 != 0:
                return False
            if re.search(r"\b(SELECT|FROM|WHERE|LIMIT|ORDER BY)\b", q, re.IGNORECASE):
                return False
            # Reject clearly non-PubTator wrappers often emitted by local models.
            if "[" in q or "]" in q:
                return False
            if re.search(r"(AND|OR|NOT)\s*$", q, re.IGNORECASE):
                return False
            if re.search(r"[@]\s*$", q):
                return False
            if q.endswith("("):
                return False
            if not re.search(r"[A-Za-z0-9]", q):
                return False
            return True

        def _fallback_boolean_query(query: str) -> str:
            q = (query or "").strip()
            if not q:
                return natural_query

            import re

            # Normalize smart quotes first
            q = q.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")

            stopwords = {
                "a", "an", "the", "and", "or", "not", "is", "are", "was", "were", "be", "been", "being",
                "have", "has", "had", "do", "does", "did", "can", "could", "should", "would", "will", "shall",
                "may", "might", "must", "what", "whats", "what's", "how", "why", "where", "when", "which", "who", "whom",
                "between", "among", "with", "without", "via", "versus", "vs", "against", "across", "for", "about",
                "relationship", "relationships", "relate", "related", "relating",
                "of", "in", "on", "at", "by", "from", "to", "into", "through", "during", "before", "after",
                "above", "below", "up", "down", "out", "off", "over", "under", "again", "further", "then", "once",
                "here", "there", "all", "any", "both", "each", "few", "more", "most", "other", "some", "such",
                "no", "nor", "only", "own", "same", "so", "than", "too", "very", "s", "t", "just", "don", "should",
                "now", "genes", "gene", "protein", "proteins", "disease", "diseases", "effect", "effects",
                "role", "roles", "impact", "impacts", "mechanism", "mechanisms", "association", "associations",
                "analysis", "study", "studies", "finding", "findings", "evaluate", "evaluating", "investigate",
                "investigating", "determine", "determining", "regulate", "regulates", "regulating", "regulation",
                "control", "controls", "controlling", "modulate", "modulates", "modulating", "modulation",
                "inhibit", "inhibits", "inhibiting", "inhibition", "activate", "activates", "activating", "activation",
                "promote", "promotes", "promoting", "promotion", "induce", "induces", "inducing", "induction",
                "treat", "treats", "treating", "treatment", "treatments", "prevent", "prevents", "preventing", "prevention",
                "upon", "within", "along", "using", "unto", "per", "also", "well", "as", "way", "ways",
                "pathway", "pathways", "link", "links", "linking", "linked", "network", "networks",
                "interact", "interacts", "interacting", "interaction", "interactions", "target", "targets", "targeting",
                "cause", "causes", "causing", "affect", "affects", "affecting", "drive", "drives", "driving",
                "result", "results", "resulting", "response", "responses"
            }

            terms: list[str] = []

            # 1. Look for known entities of interest
            if re.search(r"\b(mirna|micro ?rna)\b", q, re.IGNORECASE):
                terms.append('"miRNA"')
            if re.search(r"\bosteoporosis\b", q, re.IGNORECASE):
                terms.append('"Osteoporosis"')

            # 2. Contiguous multi-word phrase extraction
            words = re.findall(r"[A-Za-z0-9\-]+", q)
            phrases: list[str] = []
            current_group: list[str] = []

            for w in words:
                if w.lower() in stopwords:
                    if current_group:
                        phrases.append(" ".join(current_group))
                        current_group = []
                else:
                    current_group.append(w)
            if current_group:
                phrases.append(" ".join(current_group))

            for phrase in phrases:
                phrase = phrase.strip()
                if not phrase or len(phrase) < 2:
                    continue

                phrase_words = phrase.split()
                if len(phrase_words) >= 3:
                    sub_terms = [w for w in phrase_words if len(w) >= 2 and w.lower() not in stopwords]
                    for st in sub_terms:
                        candidate = f'"{st}"'
                        if candidate not in terms:
                            terms.append(candidate)
                else:
                    candidate = f'"{phrase}"'
                    if candidate not in terms:
                        terms.append(candidate)

                if len(terms) >= 4:
                    break

            if terms:
                return " AND ".join(terms[:4])

            # 3. Fallback: if the original query already contains boolean operators or entity tags, trust it
            upper_q = q.upper()
            if (
                any(op in upper_q for op in (" AND ", " OR ", " NOT "))
                or "@GENE" in upper_q
                or "@MIRNA" in upper_q
                or "@DISEASE" in upper_q
                or "@CHEMICAL" in upper_q
            ):
                return q

            if not re.search(r"[A-Za-z]", natural_query):
                return ""
            return natural_query

        try:
            logger.debug("Translating natural language query to boolean syntax.")
            is_reasoning = is_reasoning_model_name(self.model)
            raw_query = self.chat_completion_text(
                messages=[
                    {
                        "role": "user",
                        "content": f"{system_prompt}\n\nTask: Translate the following natural language query into a PubTator3 boolean query.\nQuery: {natural_query}",
                    },
                ],
                temperature=0.0,
                max_tokens=1500 if is_reasoning else 200,
            )
            logger.debug("Received boolean query candidate from provider.")

            boolean_query = _clean_boolean_query(raw_query)

            # Recovery pass for providers that often emit truncated/empty outputs.
            if not _is_valid_boolean_query(boolean_query):
                strict_prompt = (
                    "You are converting one biomedical query to PubTator boolean syntax.\n"
                    "Output exactly ONE COMPLETE line.\n"
                    "Use only quoted terms, AND/OR/NOT, and optional @GENE/@DISEASE/@CHEMICAL/@SPECIES.\n"
                    "No explanation, no markdown, no labels.\n"
                    "The query must be syntactically complete (no trailing operator or quote)."
                )
                retry_raw = self.chat_completion_text(
                    messages=[
                        {"role": "system", "content": strict_prompt},
                        {"role": "user", "content": f"Query: {natural_query}"},
                    ],
                    temperature=0.0,
                    max_tokens=1500 if is_reasoning else 80,
                )
                logger.info(f"Strict retry boolean query response: '{retry_raw}'")
                boolean_query = _clean_boolean_query(retry_raw)

            if not _is_valid_boolean_query(boolean_query):
                fallback = _fallback_boolean_query(natural_query)
                logger.warning(
                    f"Boolean query invalid after retry. Using fallback. original='{natural_query}' fallback='{fallback}'"
                )
                boolean_query = fallback

            logger.info(f"Final cleaned boolean query: '{boolean_query}'")

            return boolean_query
        except Exception as e:
            logger.error(f"LLM Error during query translation: {sanitize_error_message(str(e))}")
            return natural_query

    def summarize_abstracts(self, abstracts: list[str], prompt_instruction: str = None) -> str:
        """
        Summarizes a list of abstracts based on a prompt.
        """
        if not self.is_available():
            return "Error: LLM Client is not configured. Please set your API Key in the settings."

        if not abstracts:
            return "No abstracts provided for analysis."

        # Combine abstracts (truncate if too long - naive truncation for now)
        # Assuming avg 3 chars per token, 4000 tokens ~ 12000 chars.
        # Let's target input of ~10k chars max for safety on smaller models.
        combined_text = "\n\n".join(abstracts)
        if len(combined_text) > 12000:
            combined_text = combined_text[:12000] + "\n...(truncated)..."

        default_prompt = (
            "The following are abstracts from scientific papers. "
            "Please analyze them and summarize the key findings, relationships, and biological mechanisms described. "
            "Focus on the entities involved in the network selection."
        )

        user_prompt = prompt_instruction if prompt_instruction else default_prompt

        try:
            return self.chat_completion_text(
                messages=[
                    {
                        "role": "system",
                        "content": "You are a helpful biomedical research assistant.",
                    },
                    {"role": "user", "content": f"{user_prompt}\n\nAbstracts:\n{combined_text}"},
                ],
                temperature=0.3,
                max_tokens=800,
            )
        except Exception as e:
            logger.error(f"LLM Error during summarization: {sanitize_error_message(str(e))}")
            return f"Error during analysis: {str(e)}"

    def get_openai_models(self, api_key: str) -> list[str]:
        """
        Fetch available models from OpenAI API using the provided key.
        """
        if not api_key:
            return []

        try:
            # Create a temporary client for this request
            temp_client = OpenAI(api_key=api_key, base_url=OPENAI_BASE_URL)
            models_page = temp_client.models.list()

            # Extract model IDs
            model_ids = [m.id for m in models_page.data]

            # Keep chat/reasoning model families and filter out non-chat model families.
            chat_prefixes = ("gpt", "chatgpt", "o1", "o3", "o4")
            excluded_keywords = (
                "embedding",
                "whisper",
                "tts",
                "realtime",
                "moderation",
                "transcribe",
                "search",
                "image",
                "audio",
                "omni-moderation",
            )
            chat_models = []
            for model_id in model_ids:
                model_lower = model_id.lower()
                if not model_lower.startswith(chat_prefixes):
                    continue
                # Local model tags like "gpt-oss:20b" should never appear in OpenAI model dropdown.
                if ":" in model_lower:
                    continue
                if "instruct" in model_lower:
                    continue
                if any(keyword in model_lower for keyword in excluded_keywords):
                    continue
                chat_models.append(model_id)

            # Sort: Prioritize current recommendations
            priority_models = [
                "gpt-4o",
                "gpt-4o-mini",
                "gpt-4.1",
                "gpt-4.1-mini",
                "o4-mini",
                "o3-mini",
                "gpt-4-turbo",
                "o1-mini",
                "gpt-3.5-turbo",
            ]
            sorted_models = []

            for pm in priority_models:
                if pm in chat_models:
                    sorted_models.append(pm)
                    chat_models.remove(pm)

            # Append rest sorted alphabetically
            sorted_models.extend(sorted(chat_models))

            return sorted_models

        except Exception as e:
            logger.error(f"Error fetching OpenAI models: {sanitize_error_message(str(e))}")
            raise e

    def get_gemini_models(self, api_key: str) -> list[str]:
        """
        Fetch available Gemini generative models from Google AI API.
        Returns normalized model IDs like 'gemini-1.5-pro'.
        """
        if not api_key:
            return []

        try:
            url = "https://generativelanguage.googleapis.com/v1beta/models"
            response = requests.get(url, params={"key": api_key}, timeout=8)
            if response.status_code == 401:
                raise ValueError(
                    "Gemini authentication failed (401). Check API key validity and API restrictions."
                )
            response.raise_for_status()
            data = response.json()
            raw_models = data.get("models", [])

            model_ids = []
            for model in raw_models:
                name = model.get("name", "")  # e.g., "models/gemini-1.5-pro-latest"
                if not name.startswith("models/"):
                    continue
                normalized = name.split("/", 1)[1]
                if not normalized.startswith("gemini"):
                    continue
                if "embedding" in normalized:
                    continue
                model_ids.append(normalized)

            # Deduplicate and sort with useful defaults first.
            model_ids = sorted(set(model_ids))
            preferred = [
                "gemini-1.5-pro",
                "gemini-1.5-flash",
                "gemini-2.0-flash",
            ]
            sorted_models = []
            for p in preferred:
                for mid in model_ids:
                    if mid == p or mid.startswith(f"{p}-"):
                        if mid not in sorted_models:
                            sorted_models.append(mid)
            for mid in model_ids:
                if mid not in sorted_models:
                    sorted_models.append(mid)

            return sorted_models
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else "unknown"
            logger.error(f"Error fetching Gemini models: HTTP {status_code}")
            raise ValueError(f"Gemini models API error (HTTP {status_code}).") from e
        except Exception as e:
            logger.error(f"Error fetching Gemini models: {sanitize_error_message(str(e))}")
            raise e

    def get_groq_models(self, api_key: str) -> list[str]:
        import requests

        try:
            headers = {"Authorization": f"Bearer {api_key}"}
            response = requests.get(
                "https://api.groq.com/openai/v1/models", headers=headers, timeout=10
            )
            if response.status_code == 200:
                data = response.json().get("data", [])
                return [m.get("id") for m in data if m.get("id")]
            return []
        except Exception as e:
            logger.error(f"Failed to fetch Groq models: {sanitize_error_message(str(e))}")
            return []

    def get_anthropic_models(self, api_key: str) -> list[str]:
        """Fetch available Claude models from Anthropic API."""
        if not api_key:
            return list(ANTHROPIC_MODELS)
        try:
            if not HAS_ANTHROPIC:
                return list(ANTHROPIC_MODELS)
            client = _anthropic.Anthropic(api_key=api_key)
            models = client.models.list()
            model_ids = [m.id for m in models.data]
            return model_ids if model_ids else list(ANTHROPIC_MODELS)
        except Exception as e:
            logger.error(f"Failed to fetch Anthropic models: {sanitize_error_message(str(e))}")
            return list(ANTHROPIC_MODELS)

    def get_openrouter_models(self, api_key: str) -> list[str]:
        """
        Fetch available models from OpenRouter API using the provided key.
        OpenRouter also uses the OpenAI-compatible models.list() endpoint.
        """
        if not api_key:
            return []

        try:
            temp_client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)
            models_page = temp_client.models.list()
            model_ids = [m.id for m in models_page.data]

            # OpenRouter has 1000s of models. Let's provide some sensible sorting.
            # We'll prioritize common/recommended ones and keep the rest.
            priority_prefixes = (
                "openai/",
                "anthropic/",
                "google/",
                "meta-llama/",
                "mistralai/",
                "deepseek/",
            )

            filtered_models = []
            for mid in model_ids:
                if any(mid.startswith(p) for p in priority_prefixes):
                    filtered_models.append(mid)
                elif "/" not in mid:  # Catch-all for simple names
                    filtered_models.append(mid)

            # Sort: Priority ones first
            recommended = [
                "openai/gpt-4o-mini",
                "openai/gpt-4o",
                "anthropic/claude-3.5-sonnet",
                "deepseek/deepseek-chat",
                "google/gemini-2.0-flash-001",
                "meta-llama/llama-3.1-405b-instruct",
            ]

            sorted_models = []
            for r in recommended:
                if r in filtered_models:
                    sorted_models.append(r)
                    filtered_models.remove(r)

            sorted_models.extend(sorted(filtered_models))
            return sorted_models

        except Exception as e:
            logger.error(f"Error fetching OpenRouter models: {sanitize_error_message(str(e))}")
            raise e


# Singleton instance
llm_client = LLMClient()
