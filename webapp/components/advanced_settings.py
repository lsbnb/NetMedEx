from __future__ import annotations

import dash
import dash_bootstrap_components as dbc
from dash import dcc, html

from webapp.components.utils import generate_param_title
from webapp.utils import display

max_articles = html.Div(
    [
        generate_param_title(
            "Max Articles",
            "Set the maximum number of articles retrieved via API",
        ),
        dcc.Slider(
            10,
            3000,
            10,
            value=50,
            marks=None,
            id="max-articles",
            tooltip={"placement": "bottom", "always_visible": False},
        ),
    ],
    className="param",
)

max_edges = html.Div(
    [
        generate_param_title(
            "Max Edges",
            "Set the maximum number of edges to display in the graph (0: No limit)",
        ),
        dcc.Slider(
            0,
            1000,
            50,
            value=0,
            marks=None,
            id="max-edges",
            tooltip={"placement": "bottom", "always_visible": False},
        ),
    ],
    className="param",
)

normalization_toggle = html.Div(
    [
        generate_param_title(
            "KG Normalization",
            (
                "sapBERT-based Knowledge Graph Normalization (v1.1)\n\n"
                "Automatically merges semantically equivalent nodes (e.g., case variants, "
                "abbreviations, and synonyms) using biomedical vector embeddings trained on UMLS.\n\n"
                "💡 Reduces graph redundancy by collapsing near-duplicate entities into a single "
                "canonical node, producing a cleaner and more interpretable knowledge graph.\n\n"
                "⚠️ Requires an active LLM connection (used for embedding generation). "
                "May add processing time for large graphs."
            ),
        ),
        dbc.Checklist(
            options=[
                {
                    "label": "🧬 Enable sapBERT KG Normalization",
                    "value": "enabled",
                },
            ],
            id="normalization-toggle",
            value=[],
            switch=True,
            inline=True,
            className="mt-1",
        ),
    ],
    className="param",
)

relation_verification_toggle = html.Div(
    [
        generate_param_title(
            "Verifier / Auditor LLM (KG Direction Check & Chat Critic Agent)",
            (
                "Configure a dedicated Verifier / Auditor LLM (same provider with a different "
                "model, or a completely separate provider) used for:\n"
                "1. KG Relation-Direction Verification during semantic graph construction.\n"
                "2. Chat Scientific Critic Auditing (when '🛡️ Audit report' is checked in Chat) "
                "to catch Review-as-Causal errors, formulation conflation, and In silico mix-ups.\n\n"
                "🔎 Pick a verifier provider different from your main LLM provider when possible: "
                "an independent second model is more likely to catch errors than the same model "
                "re-asked. Leave the provider as 'Same as main provider' to pick a different "
                "model with your existing key, or choose another provider to enter its key."
            ),
        ),
        dbc.Checklist(
            options=[
                {
                    "label": "🔍 Enable relation-direction verification",
                    "value": "enabled",
                },
            ],
            id="relation-verification-toggle",
            value=["enabled"],
            switch=True,
            inline=True,
            className="mt-1 mb-2",
        ),
        html.Div(
            [
                generate_param_title(
                    "Verifier Provider",
                    "LLM provider used for the verification pass. Defaults to your main "
                    "provider if left unset; only shown once verification is enabled above.",
                ),
                dcc.Dropdown(
                    id="relation-verifier-provider",
                    options=[
                        {"label": "Same as main provider", "value": ""},
                        {"label": "OpenAI", "value": "openai"},
                        {"label": "Google Gemini", "value": "google"},
                        {"label": "OpenRouter", "value": "openrouter"},
                        {"label": "NVIDIA NIM", "value": "nvidia"},
                        {"label": "Groq", "value": "groq"},
                        {"label": "Anthropic Claude", "value": "anthropic"},
                        {"label": "Local Ollama", "value": "local"},
                    ],
                    value="",
                    clearable=False,
                    className="mb-2",
                ),
                dcc.Dropdown(
                    id="relation-verifier-model",
                    options=[{"label": "Custom...", "value": "custom"}],
                    value="custom",
                    clearable=False,
                    className="mb-1",
                ),
                html.Div(
                    [
                        dbc.Button(
                            "🔄 Refresh available models",
                            id="refresh-relation-verifier-models-btn",
                            color="secondary",
                            size="sm",
                            outline=True,
                        ),
                        html.Span(
                            id="relation-verifier-model-fetch-status",
                            className="small text-muted ms-2",
                        ),
                    ],
                    className="mb-2",
                ),
                html.Div(
                    [
                        dbc.Input(
                            id="relation-verifier-custom-model",
                            type="text",
                            placeholder="Model name (leave blank to use the provider's default)",
                            debounce=True,
                        ),
                    ],
                    id="relation-verifier-custom-model-div",
                    className="mb-2",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Verifier API Key",
                            "Only needed when the verifier provider above differs from your "
                            "main provider.",
                        ),
                        dbc.Input(
                            id="relation-verifier-api-key",
                            type="password",
                            placeholder="API key for the verifier provider above",
                            debounce=True,
                        ),
                    ],
                    id="relation-verifier-api-key-row",
                    className="mb-2",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Verifier Base URL",
                            "Only needed for Local Ollama or a custom endpoint.",
                        ),
                        dbc.Input(
                            id="relation-verifier-base-url",
                            type="text",
                            placeholder="Base URL (only needed for Local Ollama or a custom endpoint)",
                            debounce=True,
                        ),
                    ],
                    id="relation-verifier-base-url-row",
                ),
            ],
            id="relation-verifier-provider-container",
        ),
    ],
    className="param",
)

chat_model_override = html.Div(
    [
        generate_param_title(
            "Chat Model Override (optional)",
            (
                "By default, Chat answers are generated with the same model used to build "
                "the network (semantic edge extraction). Enable this to use a different, "
                "usually stronger model just for Chat -- extraction is a narrow per-article "
                "task where a cheap model does nearly as well, while Chat must read and "
                "reason across many abstracts at once, where model strength matters most. "
                "Leave the provider as 'Same as main provider' to just pick a different model "
                "with your existing key, or choose a different provider to also enter its key."
            ),
        ),
        dbc.Checklist(
            options=[
                {
                    "label": "💬 Use a different model for Chat",
                    "value": "enabled",
                },
            ],
            id="chat-model-override-toggle",
            value=[],
            switch=True,
            inline=True,
            className="mt-1 mb-2",
        ),
        html.Div(
            [
                generate_param_title(
                    "Chat Provider",
                    "LLM provider for Chat generation only.",
                ),
                dcc.Dropdown(
                    id="chat-override-provider",
                    options=[
                        {"label": "Same as main provider", "value": ""},
                        {"label": "OpenAI", "value": "openai"},
                        {"label": "Google Gemini", "value": "google"},
                        {"label": "OpenRouter", "value": "openrouter"},
                        {"label": "NVIDIA NIM", "value": "nvidia"},
                        {"label": "Groq", "value": "groq"},
                        {"label": "Anthropic Claude", "value": "anthropic"},
                        {"label": "Local Ollama", "value": "local"},
                    ],
                    value="",
                    clearable=False,
                    className="mb-2",
                ),
                dcc.Dropdown(
                    id="chat-override-model",
                    options=[{"label": "Custom...", "value": "custom"}],
                    value="custom",
                    clearable=False,
                    className="mb-1",
                ),
                html.Div(
                    [
                        dbc.Button(
                            "🔄 Refresh available models",
                            id="refresh-chat-override-models-btn",
                            color="secondary",
                            size="sm",
                            outline=True,
                        ),
                        html.Span(
                            id="chat-override-model-fetch-status",
                            className="small text-muted ms-2",
                        ),
                    ],
                    className="mb-2",
                ),
                html.Div(
                    [
                        dbc.Input(
                            id="chat-override-custom-model",
                            type="text",
                            placeholder="Model name, e.g. gpt-4o or gpt-5.6-sol",
                            debounce=True,
                        ),
                    ],
                    id="chat-override-custom-model-div",
                    className="mb-2",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Chat API Key",
                            "Only needed when the Chat provider above differs from your "
                            "main provider.",
                        ),
                        dbc.Input(
                            id="chat-override-api-key",
                            type="password",
                            placeholder="API key for the Chat provider above",
                            debounce=True,
                        ),
                    ],
                    id="chat-override-api-key-row",
                    className="mb-2",
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Chat Base URL",
                            "Only needed for Local Ollama or a custom endpoint.",
                        ),
                        dbc.Input(
                            id="chat-override-base-url",
                            type="text",
                            placeholder="Base URL (only needed for Local Ollama or a custom endpoint)",
                            debounce=True,
                        ),
                    ],
                    id="chat-override-base-url-row",
                ),
            ],
            id="chat-override-fields-container",
        ),
    ],
    className="param",
)

strict_pmid_grounding = html.Div(
    [
        generate_param_title(
            "Strict Citation Grounding for Follow-ups (optional)",
            (
                "By default, every Chat turn -- including follow-ups -- searches the full "
                "indexed literature and graph fresh. Enable this to make follow-up questions "
                "(any turn after the first) try to answer using ONLY the PMIDs your previous "
                "reply already cited first; only if that's genuinely insufficient does it widen "
                "to the full index, in which case the answer explicitly names any newly-cited "
                "PMID. This trades some follow-up flexibility for tighter, more auditable "
                "citation consistency across a multi-turn conversation, and costs up to one "
                "extra LLM call on turns that need the wider search. Has no effect on the "
                "first question of a session (there's nothing yet to ground on)."
            ),
        ),
        dbc.Checklist(
            options=[
                {
                    "label": "🔒 Ground follow-ups in previously-cited PMIDs first",
                    "value": "enabled",
                },
            ],
            id="strict-pmid-grounding-toggle",
            value=[],
            switch=True,
            inline=True,
            className="mt-1 mb-2",
        ),
    ],
    className="param",
)

network_profile = html.Div(
    [
        generate_param_title(
            "Network Resilience Profile",
            (
                "Adjust timeout ceilings & retry resilience based on your network connection:\n\n"
                "⚡ Standard Network (1.0x): Fast & responsive for normal network environments\n"
                "🐢 Slow / Unstable Network (2.0x): Extended timeouts & up to 6 retries for poor connections\n"
                "🐌 High Latency / Local LLM (3.0x): Maximum timeouts (LLM 300s, Article 900s) for heavy local models or weak connections"
            ),
        ),
        dcc.Dropdown(
            id="network-profile-selector",
            options=[
                {"label": "⚡ Standard Network (1.0x)", "value": "standard"},
                {"label": "🐢 Slow / Unstable Network (2.0x)", "value": "slow"},
                {"label": "🐌 High Latency / Local LLM (3.0x)", "value": "extreme"},
            ],
            value="standard",
            clearable=False,
            className="mt-1 mb-2",
        ),
    ],
    className="param",
)


llm_config = html.Div(
    [
        dcc.Store(id="llm-settings-store", storage_type="local"),
        dcc.Store(id="connection-revision", data=0),
        dcc.Store(id="connection-result"),
        html.Div(
            [
                html.Div("AI Connection", className="settings-section-title"),
                generate_param_title(
                    "Provider",
                    "Choose your LLM provider for AI-powered features",
                ),
                dbc.RadioItems(
                    id="llm-provider-selector",
                    options=[
                        {"label": "OpenAI", "value": "openai"},
                        {"label": "Google Gemini", "value": "google"},
                        {"label": "OpenRouter", "value": "openrouter"},
                        {"label": "NVIDIA NIM", "value": "nvidia"},
                        {"label": "Groq", "value": "groq"},
                        {"label": "Anthropic Claude", "value": "anthropic"},
                        {"label": "Local Ollama", "value": "local"},
                    ],
                    value="openai",  # Default to OpenAI
                    inline=False,
                    className="mb-1",
                ),
                html.Hr(),
                # OpenAI Configuration (shown by default)
                html.Div(
                    [
                        generate_param_title(
                            "OpenAI API Key",
                            "Enter your OpenAI API Key (starts with sk-...)",
                        ),
                        dbc.Input(
                            id="openai-api-key-input",
                            type="password",
                            placeholder="sk-...",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="openai-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                        html.Div(style={"height": "15px"}),  # Spacer
                        generate_param_title(
                            "Model",
                            (
                                "Select OpenAI model or choose Custom to specify your own.\n"
                                "💡 Recommended: gpt-4o (High Accuracy) or gpt-4o-mini (Fast & Cheap).\n"
                                "⚠️ For Semantic Analysis, use GPT-4o-mini or higher.\n"
                                "Smaller models (nano, micro, etc.) may produce empty or unreliable results, "
                                "leading to very few or no semantic edges being generated."
                            ),
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="openai-model-selector",
                                    options=[
                                        {"label": "GPT-4o (Recommended)", "value": "gpt-4o"},
                                        {"label": "GPT-4o Mini (Fast & Cheap)", "value": "gpt-4o-mini"},
                                        {"label": "GPT-4 Turbo", "value": "gpt-4-turbo"},
                                        {
                                            "label": "o1-preview (Advanced Reasoning)",
                                            "value": "o1-preview",
                                        },
                                        {"label": "o1-mini", "value": "o1-mini"},
                                        {"label": "GPT-3.5 Turbo (Legacy)", "value": "gpt-3.5-turbo"},
                                        {"label": "Custom Model...", "value": "custom"},
                                    ],
                                    value="gpt-4o-mini",  # Default
                                    clearable=False,
                                    className="mb-2",
                                    style={"flex": "1"},  # Take available space
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-openai-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2 mb-2",
                                    title="Fetch models from OpenAI",
                                ),
                            ],
                            className="d-flex align-items-center",
                        ),
                        html.Div(id="openai-model-fetch-status", className="small text-muted mb-2"),
                        # Conditional custom input (shown when "custom" selected)
                        html.Div(
                            [
                                dbc.Input(
                                    id="openai-custom-model-input",
                                    placeholder="e.g., gpt-4o-2024-08-06",
                                    debounce=True,
                                ),
                            ],
                            id="openai-custom-model-div",
                            style={"display": "none"},
                        ),
                    ],
                    id="openai-config",
                    style={"display": "block"},
                ),
                # Google Gemini Configuration
                html.Div(
                    [
                        generate_param_title(
                            "Gemini API Key",
                            "Enter your Gemini API key from Google AI Studio",
                        ),
                        dbc.Input(
                            id="google-api-key-input",
                            type="password",
                            placeholder="AIza... or AQ.A...",
                            debounce=True,
                        ),
                        html.Small(
                            "Use an API key from Google AI Studio.",
                            className="text-muted d-block mt-1",
                            style={"fontSize": "0.8rem"},
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="google-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                    ],
                    id="google-config",
                    style={"display": "none"},
                ),
                # OpenRouter Configuration
                html.Div(
                    [
                        dbc.Alert(
                            [
                                html.Strong("⚠️ KG Normalization unavailable: "),
                                "OpenRouter does not provide a native embeddings API endpoint. "
                                "The sapBERT KG Normalization feature will be disabled when using OpenRouter.",
                            ],
                            color="warning",
                            className="py-2 px-3 mb-3",
                            style={"fontSize": "0.82rem"},
                        ),
                        generate_param_title(
                            "OpenRouter API Key",
                            "Enter your OpenRouter API Key (starts with sk-or-...)",
                        ),
                        dbc.Input(
                            id="openrouter-api-key-input",
                            type="password",
                            placeholder="sk-or-...",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="openrouter-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                        html.Div(style={"height": "15px"}),
                        generate_param_title(
                            "Model",
                            "Select or fetch models from OpenRouter (e.g., anthropic/claude-3-opus).",
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="openrouter-model-selector",
                                    options=[
                                        {
                                            "label": "GPT-4o Mini (OpenRouter)",
                                            "value": "openai/gpt-4o-mini",
                                        },
                                        {
                                            "label": "Claude 3.5 Sonnet",
                                            "value": "anthropic/claude-3.5-sonnet",
                                        },
                                        {"label": "DeepSeek V3", "value": "deepseek/deepseek-chat"},
                                        {"label": "Custom...", "value": "custom"},
                                    ],
                                    value="openai/gpt-4o-mini",
                                    clearable=False,
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-openrouter-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from OpenRouter",
                                ),
                            ],
                            className="d-flex align-items-center mb-2",
                        ),
                        html.Div(id="openrouter-model-fetch-status", className="small text-muted mb-2"),
                        html.Div(
                            [
                                dbc.Input(
                                    id="openrouter-custom-model-input",
                                    placeholder="e.g., meta-llama/llama-3-70b-instruct",
                                    debounce=True,
                                ),
                            ],
                            id="openrouter-custom-model-div",
                            style={"display": "none"},
                        ),
                    ],
                    id="openrouter-config",
                    style={"display": "none"},
                ),
                # NVIDIA NIM Configuration (hidden by default)
                html.Div(
                    [
                        generate_param_title(
                            "NVIDIA API Key",
                            "API key from build.nvidia.com (starts with nvapi-...).\nFor on-premises NIM, use any non-empty value.",
                        ),
                        dbc.Input(
                            id="nvidia-api-key-input",
                            type="password",
                            placeholder="nvapi-...",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="nvidia-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                        html.Div(style={"height": "10px"}),
                        generate_param_title(
                            "Base URL",
                            "Cloud NIM: https://integrate.api.nvidia.com/v1\nOn-premises NIM: http://<host>:<port>/v1",
                        ),
                        dbc.Input(
                            id="nvidia-nim-base-url-input",
                            placeholder="https://integrate.api.nvidia.com/v1",
                            value="https://integrate.api.nvidia.com/v1",
                            debounce=True,
                        ),
                        html.Div(style={"height": "10px"}),
                        generate_param_title(
                            "Model",
                            "Select a preset NIM model or fetch the full list from your endpoint.",
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="nvidia-model-selector",
                                    options=[
                                        {
                                            "label": "Llama 3.1 70B Instruct",
                                            "value": "meta/llama-3.1-70b-instruct",
                                        },
                                        {
                                            "label": "Llama 3.1 8B Instruct",
                                            "value": "meta/llama-3.1-8b-instruct",
                                        },
                                        {
                                            "label": "Llama 3.3 70B Instruct",
                                            "value": "meta/llama-3.3-70b-instruct",
                                        },
                                        {
                                            "label": "Nemotron 70B Instruct",
                                            "value": "nvidia/llama-3.1-nemotron-70b-instruct",
                                        },
                                        {
                                            "label": "Mixtral 8x22B Instruct",
                                            "value": "mistralai/mixtral-8x22b-instruct-v0.1",
                                        },
                                        {
                                            "label": "Mistral Large",
                                            "value": "mistralai/mistral-large-latest",
                                        },
                                    ],
                                    value="meta/llama-3.1-70b-instruct",
                                    clearable=False,
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-nvidia-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from NIM endpoint",
                                ),
                            ],
                            className="d-flex align-items-center",
                        ),
                        html.Div(id="nvidia-model-fetch-status", className="small text-muted mt-1"),
                    ],
                    id="nvidia-config",
                    style={"display": "none"},
                ),
                # Groq Configuration (hidden by default)
                html.Div(
                    [
                        dbc.Alert(
                            [
                                html.Strong("⚠️ KG Normalization unavailable: "),
                                "Groq does not provide an embeddings API endpoint. "
                                "The sapBERT KG Normalization feature will be disabled when using Groq.",
                            ],
                            color="warning",
                            className="py-2 px-3 mb-3",
                            style={"fontSize": "0.82rem"},
                        ),
                        generate_param_title(
                            "Groq API Key",
                            "Enter your Groq API Key (starts with gsk_...)",
                        ),
                        dbc.Input(
                            id="groq-api-key-input",
                            type="password",
                            placeholder="gsk_...",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="groq-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                        html.Div(style={"height": "10px"}),
                        generate_param_title(
                            "Model",
                            "Select a model from Groq.",
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="groq-model-selector",
                                    options=[
                                        {
                                            "label": "Llama 3.3 70B Versatile",
                                            "value": "llama-3.3-70b-versatile",
                                        },
                                        {"label": "Llama 3.1 8B Instant", "value": "llama-3.1-8b-instant"},
                                        {"label": "Mixtral 8x7B", "value": "mixtral-8x7b-32768"},
                                        {"label": "Gemma 2 9B", "value": "gemma2-9b-it"},
                                        {"label": "Custom...", "value": "custom"},
                                    ],
                                    value="llama-3.3-70b-versatile",
                                    clearable=False,
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-groq-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from Groq",
                                ),
                            ],
                            className="d-flex align-items-center mb-2",
                        ),
                        html.Div(id="groq-model-fetch-status", className="small text-muted mb-2"),
                        html.Div(
                            [
                                dbc.Input(
                                    id="groq-custom-model-input",
                                    placeholder="e.g., llama-3.3-70b-versatile",
                                    debounce=True,
                                ),
                            ],
                            id="groq-custom-model-div",
                            style={"display": "none"},
                        ),
                    ],
                    id="groq-config",
                    style={"display": "none"},
                ),
                # Anthropic Claude Configuration (hidden by default)
                html.Div(
                    [
                        dbc.Alert(
                            [
                                html.Strong("⚠️ KG Normalization unavailable: "),
                                "Anthropic does not provide a native embeddings API. "
                                "The sapBERT KG Normalization feature will be disabled when using Claude.",
                            ],
                            color="warning",
                            className="py-2 px-3 mb-3",
                            style={"fontSize": "0.82rem"},
                        ),
                        generate_param_title(
                            "Anthropic API Key",
                            "Enter your Anthropic API Key (starts with sk-ant-...)",
                        ),
                        dbc.Input(
                            id="anthropic-api-key-input",
                            type="password",
                            placeholder="sk-ant-...",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Clear field",
                                    id="anthropic-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2",
                        ),
                        html.Div(style={"height": "10px"}),
                        generate_param_title(
                            "Model",
                            "Select a Claude model.\n💡 Recommended: claude-sonnet-4-6 (balanced) or claude-opus-4-8 (most capable).",
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="anthropic-model-selector",
                                    options=[
                                        {
                                            "label": "Claude Opus 4.8 (Most Capable)",
                                            "value": "claude-opus-4-8",
                                        },
                                        {
                                            "label": "Claude Sonnet 4.6 (Recommended)",
                                            "value": "claude-sonnet-4-6",
                                        },
                                        {"label": "Claude Haiku 4.5 (Fast)", "value": "claude-haiku-4-5"},
                                        {
                                            "label": "Claude 3.7 Sonnet",
                                            "value": "claude-3-7-sonnet-20250219",
                                        },
                                        {
                                            "label": "Claude 3.5 Sonnet",
                                            "value": "claude-3-5-sonnet-20241022",
                                        },
                                        {
                                            "label": "Claude 3.5 Haiku",
                                            "value": "claude-3-5-haiku-20241022",
                                        },
                                        {"label": "Custom...", "value": "custom"},
                                    ],
                                    value="claude-sonnet-4-6",
                                    clearable=False,
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-anthropic-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from Anthropic",
                                ),
                            ],
                            className="d-flex align-items-center mb-2",
                        ),
                        html.Div(id="anthropic-model-fetch-status", className="small text-muted mb-2"),
                        html.Div(
                            [
                                dbc.Input(
                                    id="anthropic-custom-model-input",
                                    placeholder="e.g., claude-sonnet-4-6",
                                    debounce=True,
                                ),
                            ],
                            id="anthropic-custom-model-div",
                            style={"display": "none"},
                        ),
                    ],
                    id="anthropic-config",
                    style={"display": "none"},
                ),
                # Local LLM Configuration (hidden by default)
                html.Div(
                    [
                        generate_param_title(
                            "Base URL",
                            "Local LLM endpoint (OpenAI-compatible API)",
                        ),
                        dbc.Input(
                            id="llm-base-url-input",
                            placeholder="http://localhost:11434/v1",
                            value="http://localhost:11434/v1",
                            debounce=True,
                        ),
                        html.Div(
                            [
                                dbc.Button(
                                    "Restore default URL",
                                    id="local-key-reset-btn",
                                    color="secondary",
                                    size="sm",
                                    outline=True,
                                ),
                            ],
                            className="d-flex mt-2 mb-2",
                        ),
                        generate_param_title(
                            "Model Name",
                            (
                                "Model to use (e.g., gpt-oss:20b, llama3:8b).\n"
                                "💡 Recommended: Models with 8B+ parameters (e.g., llama3:8b, mistral) for stable extraction."
                            ),
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="llm-model-input",
                                    placeholder="Select or fetch models...",
                                    options=[],
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-local-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from Local LLM",
                                ),
                            ],
                            className="d-flex align-items-center",
                        ),
                        html.Div(id="local-model-fetch-status", className="small text-muted mt-1"),
                    ],
                    id="local-llm-config",
                    style={"display": "none"},
                ),
                html.Div(
                    [
                        generate_param_title(
                            "Gemini Model",
                            (
                                "Choose a Gemini model version.\n"
                                "💡 Recommended: gemini-2.0-flash (Fast & Capable) or gemini-1.5-pro (Deep Reasoning)."
                            ),
                        ),
                        html.Div(
                            [
                                dcc.Dropdown(
                                    id="google-model-selector",
                                    options=[
                                        {
                                            "label": "gemini-2.0-flash (Latest Flash)",
                                            "value": "gemini-2.0-flash",
                                        },
                                        {"label": "gemini-1.5-pro (Reasoning)", "value": "gemini-1.5-pro"},
                                        {"label": "gemini-1.5-flash", "value": "gemini-1.5-flash"},
                                    ],
                                    value="gemini-2.0-flash",
                                    clearable=False,
                                    style={"flex": "1"},
                                ),
                                dbc.Button(
                                    html.I(className="bi bi-arrow-clockwise"),
                                    id="refresh-google-models-btn",
                                    color="secondary",
                                    outline=True,
                                    className="ms-2",
                                    title="Fetch models from Gemini",
                                ),
                            ],
                            className="d-flex align-items-center",
                        ),
                        html.Div(id="google-model-fetch-status", className="small text-muted mt-1"),
                        generate_param_title(
                            "Safety Settings",
                            "Gemini content filtering level.",
                        ),
                        dcc.Dropdown(
                            id="google-safety-setting",
                            options=[
                                {"label": "Unrestricted", "value": "none"},
                                {"label": "Low Filtering", "value": "low"},
                                {"label": "Moderate Filtering", "value": "medium"},
                            ],
                            value="medium",
                            clearable=False,
                        ),
                    ],
                    id="google-params-config",
                    className="mt-2",
                    style={"display": "none"},
                ),
                html.Hr(),
                html.Div("Not tested", id="llm-config-status", role="status",
                         className="small text-secondary mb-2 text-break"),
                dbc.Button("Test & Connect", id="verify-llm-connection-btn",
                           color="primary", className="w-100"),
                html.Div("Sends a short test message. API charges may apply.",
                         className="small text-muted mt-1"),
                dbc.Checkbox(id="save-verified-settings", value=False, disabled=True,
                             label="Save as server default", className="mt-3"),
                html.Div(id="llm-save-help", className="small text-muted"),
                html.Div(id="llm-save-status", role="status", className="small mt-1"),
            ],
            id="connection-fields",
            className="settings-section-card",
        ),
    ],
    className="param",
)


advanced_settings_panel = html.Div(
    [
        html.Div(
            [
                html.H4("Advanced Settings", className="mb-0 fw-semibold"),
                html.Button(
                    type="button",
                    className="btn-close",
                    id="close-advanced-settings-btn",
                    **{"aria-label": "Close"},
                ),
            ],
            className="d-flex justify-content-between align-items-center mb-2",
        ),
        dbc.Tabs(
            [
                dbc.Tab(
                    html.Div(llm_config, className="pt-2"),
                    label="AI Connection",
                    tab_id="tab-llm",
                ),
                dbc.Tab(
                    html.Div(
                        [
                            html.Div(
                                [
                                    html.Div(
                                        "Literature & Graph Limits",
                                        className="settings-section-title",
                                    ),
                                    max_articles,
                                    max_edges,
                                    network_profile,
                                ],
                                className="settings-section-card",
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        "Quality & Grounding",
                                        className="settings-section-title",
                                    ),
                                    normalization_toggle,
                                    relation_verification_toggle,
                                    strict_pmid_grounding,
                                ],
                                className="settings-section-card",
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        "Chat Model Override",
                                        className="settings-section-title",
                                    ),
                                    chat_model_override,
                                ],
                                className="settings-section-card",
                            ),
                        ],
                        className="pt-2",
                    ),
                    label="Search & Graph",
                    tab_id="tab-graph",
                ),
            ],
            id="advanced-settings-tabs",
            active_tab="tab-llm",
            className="settings-tabs mb-2",
        ),
        dbc.Button(
            "Close",
            id="close-advanced-settings-btn-bottom",
            color="secondary",
            outline=True,
            className="w-100 mt-3",
        ),
    ],
    id="advanced-settings-collapse",
    className="settings-collapse",
    style=display.none,
)

advanced_settings = html.Div(
    [
        dbc.Button(
            html.Img(src=dash.get_asset_url("icon_config.svg"), width=22, height=22),
            # "Settings",
            id="advanced-settings-btn",
            className="btn-secondary settings",
        ),
        html.Span(
            [
                html.Img(src=dash.get_asset_url("icon_info.svg"), className="info-img"),
            ],
            className="info-outer info-right",
            **{
                "data-tooltip": "Settings for LLM configuration and fetching PubMed literature",
                "data-x": "0px",
                "data-y": "0px",
            },
        ),
    ],
    id="advanced-settings",
    className="settings-container",
)
