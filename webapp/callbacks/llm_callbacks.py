from __future__ import annotations

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

import dash
import requests
from dash import ClientsideFunction, Input, Output, State, no_update
from dotenv import set_key
from flask import request

from webapp.llm import (
    NVIDIA_NIM_BASE_URL,
    LLMClient,
    get_provider_api_key,
    initialize_llm_client_from_settings,
    llm_client,
    normalize_model_for_provider,
)
from webapp.llm import (
    sanitize_error_message as _sanitize_error_message,
)

logger = logging.getLogger(__name__)

STANDARD_OPENAI_MODELS = [
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4-turbo",
    "o1-preview",
    "o1-mini",
    "gpt-3.5-turbo",
]


def _normalize_local_base_url(base_url: str | None) -> str:
    """Normalize Ollama/OpenAI-compatible base URL to include /v1."""
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return "http://localhost:11434/v1"
    if raw.endswith("/v1"):
        return raw
    return f"{raw}/v1"


def _default_settings() -> dict:
    return {
        "provider": "openai",
        "openai_api_key": "",
        "openai_model": "gpt-4o-mini",
        "openai_custom_model": "",
        "google_api_key": "",
        "google_model": "gemini-1.5-pro",
        "google_safety_setting": "medium",
        "local_base_url": "http://localhost:11434/v1",
        "local_model": "",
        "local_model_options": [],
        "openrouter_api_key": "",
        "openrouter_model": "openai/gpt-4o-mini",
        "openrouter_custom_model": "",
        "nvidia_api_key": "",
        "nvidia_nim_base_url": NVIDIA_NIM_BASE_URL,
        "nvidia_model": "meta/llama-3.1-70b-instruct",
        "groq_api_key": "",
        "groq_model": "llama-3.3-70b-versatile",
        "groq_custom_model": "",
        "anthropic_api_key": "",
        "anthropic_model": "claude-sonnet-4-6",
        "anthropic_custom_model": "",
    }


def _settings_from_env() -> dict:
    settings = _default_settings()
    provider = os.getenv("LLM_PROVIDER", "").strip()
    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
    google_api_key = (
        os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
    )
    base_url = os.getenv("OPENAI_BASE_URL", "").strip()
    model = os.getenv("OPENAI_MODEL", "").strip()
    embedding_model = os.getenv("EMBEDDING_MODEL", "").strip()
    google_model = os.getenv("GOOGLE_MODEL", "").strip()
    local_base_url = os.getenv("LOCAL_LLM_BASE_URL", "").strip()
    local_model = os.getenv("LOCAL_LLM_MODEL", "").strip()

    if not provider:
        if openai_api_key == "local-dummy-key" or local_base_url:
            provider = "local"
        elif google_api_key or "generativelanguage.googleapis.com" in base_url:
            provider = "google"
        elif "openrouter.ai" in base_url:
            provider = "openrouter"
        else:
            provider = "openai"

    settings["provider"] = provider
    if provider == "openai":
        settings["openai_api_key"] = ""
        normalized = normalize_model_for_provider("openai", model)
        if normalized:
            if model in STANDARD_OPENAI_MODELS:
                settings["openai_model"] = normalized
            else:
                if normalized in STANDARD_OPENAI_MODELS:
                    settings["openai_model"] = normalized
                else:
                    settings["openai_model"] = "custom"
                    settings["openai_custom_model"] = normalized
        if embedding_model:
            settings["local_embedding_model"] = embedding_model
    elif provider == "google":
        settings["google_api_key"] = ""
        settings["google_model"] = google_model or model or settings["google_model"]
        settings["google_safety_setting"] = os.getenv("GOOGLE_SAFETY_SETTING", "medium")
    elif provider == "openrouter":
        settings["openrouter_api_key"] = ""
        settings["openrouter_model"] = normalize_model_for_provider(
            "openrouter",
            model or os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini"),
        )
        if settings["openrouter_model"] not in [
            "openai/gpt-4o-mini",
            "anthropic/claude-3.5-sonnet",
            "deepseek/deepseek-chat",
        ]:
            settings["openrouter_custom_model"] = settings["openrouter_model"]
            settings["openrouter_model"] = "custom"
    elif provider == "nvidia":
        settings["nvidia_api_key"] = ""
        settings["nvidia_nim_base_url"] = os.getenv("NVIDIA_NIM_BASE_URL", NVIDIA_NIM_BASE_URL)
        settings["nvidia_model"] = os.getenv("NVIDIA_NIM_MODEL", "meta/llama-3.1-70b-instruct")
    elif provider == "groq":
        settings["groq_api_key"] = ""
        settings["groq_model"] = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        settings["groq_custom_model"] = ""
    elif provider == "anthropic":
        settings["anthropic_api_key"] = ""
        settings["anthropic_model"] = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        settings["anthropic_custom_model"] = ""
    else:
        chosen_local_url = local_base_url or base_url
        chosen_local_model = local_model or model
        settings["local_base_url"] = chosen_local_url or settings["local_base_url"]
        settings["local_model"] = chosen_local_model
        settings["local_model_options"] = (
            [{"label": chosen_local_model, "value": chosen_local_model}]
            if chosen_local_model
            else []
        )
    return settings


def _merge_store_settings(store_data: dict | None) -> dict:
    settings = _settings_from_env()
    if not isinstance(store_data, dict):
        return settings
    merged = settings.copy()
    secret_keys = {k for k in settings if k.endswith("_api_key")}
    merged.update({k: v for k, v in store_data.items() if v is not None and k not in secret_keys})
    return merged


def _resolve_effective_provider_key_url(
    override_provider,
    override_api_key,
    override_base_url,
    main_provider,
    main_keys: dict,
    main_base_url,
):
    """"Same as main provider" resolution shared by the Chat Model Override and
    Verifier Provider fetch buttons: an explicitly different provider must use
    its own key/URL fields; otherwise reuse whichever main-provider key applies,
    so the user isn't forced to retype a key they already entered above.

    `main_keys`/`main_base_url` come from the raw Advanced Settings form fields,
    which are empty for anyone running on a server-side .env key they never typed
    into the browser -- e.g. `OPENAI_API_KEY` set in the environment rather than
    pasted into the OpenAI API Key input. Falls back to `get_provider_api_key`,
    the same per-provider env var resolution Connection initialization already
    uses, so "Same as main provider" works regardless of *how* that provider's
    credential is configured. This intentionally does not depend on what
    `llm_client` currently has loaded -- it must resolve correctly even before
    the user has ever clicked Test & Connect.

    Module-level (not nested in `callbacks(app)`) so it's directly unit-testable.
    """
    main_provider = (main_provider or "openai").strip().lower()
    override_provider = (override_provider or "").strip().lower()
    is_different = bool(override_provider) and override_provider != main_provider
    effective_provider = override_provider or main_provider

    if is_different:
        effective_key = override_api_key
        effective_url = override_base_url
    else:
        effective_key = override_api_key or main_keys.get(effective_provider)
        effective_url = override_base_url or main_base_url

    if not effective_key:
        effective_key = get_provider_api_key(effective_provider, None)
    if not effective_url and effective_provider == "local":
        effective_url = os.getenv("LOCAL_LLM_BASE_URL")

    return effective_provider, effective_key, effective_url


CONNECTION_FIELDS = {
    "provider": "llm-provider-selector",
    "openai_api_key": "openai-api-key-input",
    "openai_model": "openai-model-selector",
    "openai_custom_model": "openai-custom-model-input",
    "google_api_key": "google-api-key-input",
    "google_model": "google-model-selector",
    "google_safety_setting": "google-safety-setting",
    "local_base_url": "llm-base-url-input",
    "local_model": "llm-model-input",
    "openrouter_api_key": "openrouter-api-key-input",
    "openrouter_model": "openrouter-model-selector",
    "openrouter_custom_model": "openrouter-custom-model-input",
    "nvidia_api_key": "nvidia-api-key-input",
    "nvidia_nim_base_url": "nvidia-nim-base-url-input",
    "nvidia_model": "nvidia-model-selector",
    "groq_api_key": "groq-api-key-input",
    "groq_model": "groq-model-selector",
    "groq_custom_model": "groq-custom-model-input",
    "anthropic_api_key": "anthropic-api-key-input",
    "anthropic_model": "anthropic-model-selector",
    "anthropic_custom_model": "anthropic-custom-model-input",
}
_SERVER_CONFIG = Path(__file__).resolve().parents[2] / ".env"
_CONFIG_LOCK = Lock()
_PROVIDERS = {"openai", "google", "openrouter", "nvidia", "groq", "anthropic", "local"}


def _can_save_defaults():
    # This app has no administrator role. Keep remote and proxied requests read-only.
    return (
        os.getenv("NETMEDEX_ALLOW_WEB_ENV_WRITE", "").lower() in {"1", "true", "yes"}
        and request.remote_addr in {"127.0.0.1", "::1"}
        and not any(h.lower().startswith(("forwarded", "x-forwarded-")) for h in request.headers.keys())
    )


def _save_defaults(client):
    if not _can_save_defaults():
        raise PermissionError("Server defaults are read-only")
    provider = client.provider
    prefix = {"google": "GEMINI", "local": "LOCAL_LLM"}.get(provider, provider.upper())
    model_prefix = {"google": "GOOGLE", "nvidia": "NVIDIA_NIM"}.get(provider, prefix)
    updates = {
        "LLM_PROVIDER": provider,
        "OPENAI_MODEL": client.model,
        "OPENAI_BASE_URL": client.base_url,
        "EMBEDDING_MODEL": client.embedding_model,
        f"{prefix}_API_KEY": client.api_key,
        f"{model_prefix}_MODEL": client.model,
    }
    if provider in {"local", "nvidia"}:
        updates[f"{model_prefix}_BASE_URL"] = client.base_url
    if provider == "google":
        updates["GOOGLE_SAFETY_SETTING"] = client.safety_setting
    with _CONFIG_LOCK, TemporaryDirectory(dir=_SERVER_CONFIG.parent) as folder:
        staged = Path(folder) / ".env"
        staged.write_bytes(_SERVER_CONFIG.read_bytes() if _SERVER_CONFIG.exists() else b"")
        for name, value in updates.items():
            if not value or any(ch in value for ch in ("\r", "\n", "\x00", "${")):
                raise ValueError("Invalid configuration value")
            if not set_key(str(staged), name, value, quote_mode="never")[0]:
                raise OSError("Unable to save server configuration")
        staged.chmod(0o600)
        staged.replace(_SERVER_CONFIG)


def _test_and_connect(settings, save):
    provider = settings["provider"]
    if provider not in _PROVIDERS:
        return {"error": "Choose a provider."}
    model = settings.get(f"{provider}_model")
    if model == "custom":
        model = settings.get(f"{provider}_custom_model")
    if not (model or "").strip():
        return {"error": "Select or enter a model."}
    if provider == "local" and not (settings.get("local_base_url") or "").strip():
        return {"error": "Enter the local server URL."}
    if not get_provider_api_key(provider, settings.get(f"{provider}_api_key")):
        return {"error": "Enter an API key or configure one on the server."}
    if provider == "local":
        settings["local_base_url"] = _normalize_local_base_url(settings["local_base_url"])
    try:
        candidate = LLMClient()
        initialize_llm_client_from_settings(candidate, **settings)
        reply = candidate.chat_completion_text(
            [{"role": "user", "content": "Reply only with OK."}],
            max_tokens=256, timeout=45.0,
        )
        if not (reply or "").strip():
            return {"error": "Empty model response. Check the model and retry."}
    except Exception as exc:
        # Provider errors can echo credentials. Never pass their raw text to Dash.
        code = getattr(exc, "status_code", None)
        reason = {
            401: "Check the API key.", 403: "Check model access.",
            404: "Check the endpoint and model name.", 429: "Check quota or retry later.",
        }.get(code, "Check the endpoint, credentials and model, then retry.")
        return {"error": reason}
    # Keep the shared object identity used by search and chat. Never install a failed candidate.
    with _CONFIG_LOCK:
        for attr in ("provider", "api_key", "model", "base_url", "safety_setting",
                     "embedding_model", "client", "anthropic_client"):
            setattr(llm_client, attr, getattr(candidate, attr))
    result = {"provider": provider, "model": candidate.model, "save": ""}
    if save:
        try:
            _save_defaults(candidate)
            result["save"] = "Server default saved."
        except PermissionError:
            result["save"] = "Not saved. Server defaults are read-only."
        except Exception:
            result["save"] = "Not saved. Check server file permissions."
    return result


def callbacks(app):
    # Load from localStorage first, fallback to env.
    @app.callback(
        [
            Output("llm-provider-selector", "value"),
            Output("openai-api-key-input", "value"),
            Output("openai-model-selector", "value"),
            Output("openai-custom-model-input", "value"),
            Output("google-api-key-input", "value"),
            Output("google-model-selector", "value"),
            Output("google-safety-setting", "value"),
            Output("llm-base-url-input", "value"),
            Output("llm-model-input", "value"),
            Output("llm-model-input", "options"),
            Output("openrouter-api-key-input", "value"),
            Output("openrouter-model-selector", "value"),
            Output("openrouter-custom-model-input", "value"),
            Output("nvidia-api-key-input", "value"),
            Output("nvidia-nim-base-url-input", "value"),
            Output("nvidia-model-selector", "value"),
            Output("groq-api-key-input", "value"),
            Output("groq-model-selector", "value"),
            Output("groq-custom-model-input", "value"),
            Output("anthropic-api-key-input", "value"),
            Output("anthropic-model-selector", "value"),
            Output("anthropic-custom-model-input", "value"),
        ],
        Input("main-container", "id"),
        State("llm-settings-store", "data"),
    )
    def load_llm_configuration(_, store_data):
        try:
            settings = _merge_store_settings(store_data)
            return (
                settings["provider"],
                settings["openai_api_key"],
                settings["openai_model"],
                settings["openai_custom_model"],
                settings["google_api_key"],
                settings["google_model"],
                settings["google_safety_setting"],
                settings["local_base_url"],
                settings["local_model"],
                settings["local_model_options"],
                settings["openrouter_api_key"],
                settings["openrouter_model"],
                settings["openrouter_custom_model"],
                settings["nvidia_api_key"],
                settings["nvidia_nim_base_url"],
                settings["nvidia_model"],
                settings["groq_api_key"],
                settings["groq_model"],
                settings["groq_custom_model"],
                settings["anthropic_api_key"],
                settings["anthropic_model"],
                settings["anthropic_custom_model"],
            )
        except Exception as e:
            logger.error(f"Error loading LLM configuration: {_sanitize_error_message(str(e))}")
            return (dash.no_update,) * 22

    @app.callback(
        Output("llm-settings-store", "data"),
        [
            Input("llm-provider-selector", "value"),
            Input("openai-api-key-input", "value"),
            Input("openai-model-selector", "value"),
            Input("openai-custom-model-input", "value"),
            Input("google-api-key-input", "value"),
            Input("google-model-selector", "value"),
            Input("google-safety-setting", "value"),
            Input("llm-base-url-input", "value"),
            Input("llm-model-input", "value"),
            Input("llm-model-input", "options"),
            Input("openrouter-api-key-input", "value"),
            Input("openrouter-model-selector", "value"),
            Input("openrouter-custom-model-input", "value"),
            Input("nvidia-api-key-input", "value"),
            Input("nvidia-nim-base-url-input", "value"),
            Input("nvidia-model-selector", "value"),
            Input("groq-api-key-input", "value"),
            Input("groq-model-selector", "value"),
            Input("groq-custom-model-input", "value"),
            Input("anthropic-api-key-input", "value"),
            Input("anthropic-model-selector", "value"),
            Input("anthropic-custom-model-input", "value"),
        ],
    )
    def persist_llm_settings(
        provider,
        _openai_api_key,
        openai_model,
        openai_custom_model,
        _google_api_key,
        google_model,
        google_safety_setting,
        local_base_url,
        local_model,
        local_model_options,
        _openrouter_api_key,
        openrouter_model,
        openrouter_custom_model,
        _nvidia_api_key,
        nvidia_nim_base_url,
        nvidia_model,
        _groq_api_key,
        groq_model,
        groq_custom_model,
        _anthropic_api_key,
        anthropic_model,
        anthropic_custom_model,
    ):
        return {
            "provider": provider,
            "openai_api_key": "",
            "openai_model": openai_model or "gpt-4o-mini",
            "openai_custom_model": openai_custom_model or "",
            "google_api_key": "",
            "google_model": google_model or "gemini-1.5-pro",
            "google_safety_setting": google_safety_setting or "medium",
            "local_base_url": local_base_url or "http://localhost:11434/v1",
            "local_model": local_model or "",
            "local_model_options": local_model_options or [],
            "openrouter_api_key": "",
            "openrouter_model": openrouter_model or "openai/gpt-4o-mini",
            "openrouter_custom_model": openrouter_custom_model or "",
            "nvidia_api_key": "",
            "nvidia_nim_base_url": nvidia_nim_base_url or NVIDIA_NIM_BASE_URL,
            "nvidia_model": nvidia_model or "meta/llama-3.1-70b-instruct",
            "groq_api_key": "",
            "groq_model": groq_model or "llama-3.3-70b-versatile",
            "groq_custom_model": groq_custom_model or "",
            "anthropic_api_key": "",
            "anthropic_model": anthropic_model or "claude-sonnet-4-6",
            "anthropic_custom_model": anthropic_custom_model or "",
        }

    # Toggle provider-specific sections.
    @app.callback(
        [
            Output("openai-config", "style"),
            Output("google-config", "style"),
            Output("openrouter-config", "style"),
            Output("nvidia-config", "style"),
            Output("groq-config", "style"),
            Output("anthropic-config", "style"),
            Output("local-llm-config", "style"),
            Output("google-params-config", "style"),
        ],
        Input("llm-provider-selector", "value"),
    )
    def toggle_llm_config(provider):
        none = {"display": "none"}
        block = {"display": "block"}
        if provider == "openai":
            return block, none, none, none, none, none, none, none
        if provider == "google":
            return none, block, none, none, none, none, none, block
        if provider == "openrouter":
            return none, none, block, none, none, none, none, none
        if provider == "nvidia":
            return none, none, none, block, none, none, none, none
        if provider == "groq":
            return none, none, none, none, block, none, none, none
        if provider == "anthropic":
            return none, none, none, none, none, block, none, none
        # local
        return none, none, none, none, none, none, block, none

    @app.callback(
        Output("openai-custom-model-div", "style"),
        Input("openai-model-selector", "value"),
    )
    def toggle_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    @app.callback(
        Output("openrouter-custom-model-div", "style"),
        Input("openrouter-model-selector", "value"),
    )
    def toggle_openrouter_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    @app.callback(
        Output("groq-custom-model-div", "style"),
        Input("groq-model-selector", "value"),
    )
    def toggle_groq_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    @app.callback(
        Output("anthropic-custom-model-div", "style"),
        Input("anthropic-model-selector", "value"),
    )
    def toggle_anthropic_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    @app.callback(
        Output("save-verified-settings", "disabled"),
        Output("llm-save-help", "children"),
        Input("main-container", "id"),
    )
    def connection_permissions(_):
        if _can_save_defaults():
            return False, "After a successful test, save the key and settings for all server users."
        return True, "Server saving is disabled. Only trusted local installations can enable it."

    # Store only a change counter, never credentials. Ignore background updates to hidden providers.
    app.clientside_callback(
        """
        function(provider, ...args) {
            const ctx = dash_clientside.callback_context;
            const prefix = provider === "local" ? "llm-" : provider + "-";
            const changed = ctx.triggered.some(t =>
                t.prop_id === "llm-provider-selector.value" || t.prop_id.startsWith(prefix));
            return changed ? (args.at(-1) || 0) + 1 : dash_clientside.no_update;
        }
        """,
        Output("connection-revision", "data"),
        [Input(field, "value") for field in CONNECTION_FIELDS.values()],
        State("connection-revision", "data"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("connection-result", "data"),
        Input("verify-llm-connection-btn", "n_clicks"),
        [State("connection-revision", "data"), State("save-verified-settings", "value"),
         *[State(field, "value") for field in CONNECTION_FIELDS.values()]],
        running=[(Output("verify-llm-connection-btn", "disabled"), True, False),
                 (Output("connection-fields", "style"), {"pointerEvents": "none"}, {})],
        prevent_initial_call=True,
    )
    def verify_llm_connection(clicks, revision, save, *values):
        if not clicks:
            raise dash.exceptions.PreventUpdate
        settings = dict(zip(CONNECTION_FIELDS, values, strict=True))
        return {"revision": revision, **_test_and_connect(settings, save)}

    app.clientside_callback(
        """
        function(result, revision, busy, save, provider, ...args) {
            const [override, otherProvider, otherModel, custom] = args.slice(-4);
            const inputs = dash_clientside.callback_context.inputs;
            const selected = provider === 'local' ? inputs['llm-model-input.value']
                : inputs[provider + '-model-selector.value'];
            const model = selected === 'custom' ? inputs[provider + '-custom-model-input.value'] : selected;
            const names = {openai:'OpenAI', local:'Local', google:'Gemini', nvidia:'NVIDIA',
                           groq:'Groq', anthropic:'Anthropic', openrouter:'OpenRouter'};
            const current = result && result.revision === revision;
            const ok = current && !result.error;
            let status = 'Not tested', color = 'secondary', action = 'Test & Connect';
            let label = (names[provider] || provider) + ' · ' + (model || 'Select a model');
            let detail = '';
            if (busy) {
                status = 'Connecting…'; color = 'primary'; action = 'Testing…';
            } else if (result && !current) {
                status = 'Settings changed — test again'; color = 'warning-emphasis';
            } else if (current && result.error) {
                status = 'Connection failed. ' + result.error; color = 'danger';
            } else if (ok) {
                label = names[result.provider] + ' · ' + result.model;
                status = 'Connected · ' + label + ' · Model response verified';
                color = 'success'; action = 'Test Again'; detail = result.save;
            }
            if (save && !busy) {
                action = 'Test, Connect & Save';
            }
            const statusClass = 'small mb-2 text-break fw-semibold text-' + color;
            let title = status;
            if ((override || []).includes('enabled')) {
                const name = otherModel === 'custom' ? custom : otherModel;
                label = (names[otherProvider || provider] || provider) + ' · ' + (name || model || 'Chat');
                title = 'Chat override · Not tested by the main connection test';
                color = 'secondary';
            }
            return [status, statusClass,
                    action, detail, '● ' + label, 'Open AI settings · ' + label + ' · ' + title,
                    'text-' + color];
        }
        """,
        [Output("llm-config-status", "children"), Output("llm-config-status", "className"),
         Output("verify-llm-connection-btn", "children"), Output("llm-save-status", "children"),
         Output("nexia-connection-label", "children"), Output("nexia-connection-btn", "title"),
         Output("nexia-connection-label", "className")],
        [Input("connection-result", "data"), Input("connection-revision", "data"),
         Input("verify-llm-connection-btn", "disabled"), Input("save-verified-settings", "value"),
         *[Input(field, "value") for field in CONNECTION_FIELDS.values()],
         Input("chat-model-override-toggle", "value"), Input("chat-override-provider", "value"),
         Input("chat-override-model", "value"), Input("chat-override-custom-model", "value")],
    )

    @app.callback(
        [
            Output("openai-api-key-input", "value", allow_duplicate=True),
            Output("google-api-key-input", "value", allow_duplicate=True),
            Output("openrouter-api-key-input", "value", allow_duplicate=True),
            Output("nvidia-api-key-input", "value", allow_duplicate=True),
            Output("groq-api-key-input", "value", allow_duplicate=True),
            Output("anthropic-api-key-input", "value", allow_duplicate=True),
            Output("llm-base-url-input", "value", allow_duplicate=True),
        ],
        [
            Input("openai-key-reset-btn", "n_clicks"),
            Input("google-key-reset-btn", "n_clicks"),
            Input("openrouter-key-reset-btn", "n_clicks"),
            Input("nvidia-key-reset-btn", "n_clicks"),
            Input("groq-key-reset-btn", "n_clicks"),
            Input("anthropic-key-reset-btn", "n_clicks"),
            Input("local-key-reset-btn", "n_clicks"),
        ],
        prevent_initial_call=True,
    )
    def reset_llm_key(
        openai_reset, google_reset, openrouter_reset, nvidia_reset, groq_reset, anthropic_reset, local_reset,
    ):
        ctx = dash.callback_context
        if not ctx.triggered:
            raise dash.exceptions.PreventUpdate
        triggered_id = ctx.triggered[0]["prop_id"].split(".")[0]
        provider_key_index = {
            "openai-key-reset-btn": 0,
            "google-key-reset-btn": 1,
            "openrouter-key-reset-btn": 2,
            "nvidia-key-reset-btn": 3,
            "groq-key-reset-btn": 4,
            "anthropic-key-reset-btn": 5,
            "local-key-reset-btn": 6,
        }
        key_idx = provider_key_index.get(triggered_id)
        keys_output = [no_update] * 7
        if key_idx is not None:
            if key_idx == 6:
                keys_output[6] = "http://localhost:11434/v1"
            else:
                keys_output[key_idx] = ""
        return keys_output

    @app.callback(
        Output("ai-search-toggle", "value"),
        Output("edge-method", "value"),
        Input("llm-settings-store", "data"),
        prevent_initial_call=False,
    )
    def sync_ai_toggle_from_server(_store):
        """Enable AI Search on page load when the server LLM client is already configured."""
        if llm_client.client or llm_client.anthropic_client:
            return True, "semantic"
        return no_update, no_update

    @app.callback(
        Output("normalization-toggle", "value"),
        [
            Input("llm-settings-store", "data"),
            Input("llm-config-status", "children"),
        ],
        prevent_initial_call=False,
    )
    def sync_normalization_toggle(_store, verify_status):
        """Enable KG Normalization only when an LLM client is available.

        Fires on page load (via llm-settings-store) and after each LLM
        verification attempt (via llm-config-status), so the toggle
        accurately reflects whether normalization can actually run.
        """
        if llm_client.client or llm_client.anthropic_client:
            return ["enabled"]
        if isinstance(verify_status, str) and verify_status.startswith("Connected"):
            return ["enabled"]
        return []

    app.clientside_callback(
        ClientsideFunction(namespace="clientside", function_name="sync_llm_toggles"),
        [
            Output("ai-search-toggle", "value", allow_duplicate=True),
            Output("edge-method", "value", allow_duplicate=True),
        ],
        [
            Input("llm-provider-selector", "value"),
            Input("openai-api-key-input", "value"),
            Input("google-api-key-input", "value"),
            Input("google-model-selector", "value"),
            Input("llm-base-url-input", "value"),
            Input("llm-model-input", "value"),
            Input("openrouter-api-key-input", "value"),
            Input("openrouter-model-selector", "value"),
            Input("groq-api-key-input", "value"),
            Input("groq-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )

    @app.callback(
        [
            Output("llm-model-input", "options", allow_duplicate=True),
            Output("local-model-fetch-status", "children"),
        ],
        Input("refresh-local-models-btn", "n_clicks"),
        State("llm-base-url-input", "value"),
        prevent_initial_call=True,
    )
    def fetch_local_models(n_clicks, base_url):
        if not n_clicks or not base_url:
            raise dash.exceptions.PreventUpdate
        try:
            base = (base_url or "").strip().rstrip("/")
            if not base:
                return no_update, "⚠️ Enter Local base URL first"

            # Try OpenAI-compatible endpoints first, then native Ollama tags endpoint.
            candidates = [
                f"{base}/models",
                f"{base}/v1/models",
                f"{base}/api/tags",
            ]

            for url in candidates:
                try:
                    response = requests.get(url, timeout=5)
                except Exception:
                    continue
                if response.status_code != 200:
                    continue
                payload = response.json() if response.content else {}
                if url.endswith("/api/tags"):
                    models_list = payload.get("models", [])
                    options = [
                        {"label": m.get("name", "unknown"), "value": m.get("name", "unknown")}
                        for m in models_list
                    ]
                else:
                    models_list = payload.get("data", [])
                    options = [
                        {"label": m.get("id", "unknown"), "value": m.get("id", "unknown")}
                        for m in models_list
                    ]
                options = [o for o in options if o["value"] and o["value"] != "unknown"]
                if options:
                    return options, f"{len(options)} models available"

            return (
                no_update,
                "❌ Could not fetch models. Try URL like http://<host>:11434 or .../v1",
            )
        except Exception as e:
            logger.error(f"Error fetching local models: {_sanitize_error_message(str(e))}")
            return no_update, "❌ Error: Could not connect"

    @app.callback(
        [
            Output("openrouter-model-selector", "options", allow_duplicate=True),
            Output("openrouter-model-fetch-status", "children", allow_duplicate=True),
            Output("openrouter-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-openrouter-models-btn", "n_clicks"),
        [
            State("openrouter-api-key-input", "value"),
            State("openrouter-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_openrouter_models(n_clicks, api_key, current_value):
        api_key = api_key or os.getenv("OPENROUTER_API_KEY", "").strip()
        if not n_clicks or not api_key:
            return no_update, "⚠️ Enter OpenRouter API key first", no_update
        try:
            models = llm_client.get_openrouter_models(api_key)
            if not models:
                return no_update, "❌ No models found", no_update
            new_options = [{"label": m, "value": m} for m in models]
            new_options.append({"label": "Custom Model...", "value": "custom"})
            new_value = current_value
            if current_value not in models and current_value != "custom":
                new_value = "openai/gpt-4o-mini" if "openai/gpt-4o-mini" in models else models[0]
            return new_options, f"{len(models)} models available", new_value
        except Exception as e:
            logger.error(f"Error fetching OpenRouter models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ Fetch failed: {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        [
            Output("nvidia-model-selector", "options", allow_duplicate=True),
            Output("nvidia-model-fetch-status", "children"),
            Output("nvidia-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-nvidia-models-btn", "n_clicks"),
        [
            State("nvidia-api-key-input", "value"),
            State("nvidia-nim-base-url-input", "value"),
            State("nvidia-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_nvidia_models(n_clicks, api_key, base_url, current_value):
        if not n_clicks:
            raise dash.exceptions.PreventUpdate
        api_key = api_key or os.getenv("NVIDIA_API_KEY", "").strip()
        nim_url = (base_url or NVIDIA_NIM_BASE_URL).rstrip("/")
        if not api_key:
            return no_update, "⚠️ Enter NVIDIA API key first", no_update
        try:
            resp = requests.get(
                f"{nim_url}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10,
            )
            if resp.status_code != 200:
                return no_update, f"❌ HTTP {resp.status_code}: {resp.text[:120]}", no_update
            data = resp.json().get("data", [])
            options = [{"label": m["id"], "value": m["id"]} for m in data if m.get("id")]
            if not options:
                return no_update, "❌ No models returned", no_update
            new_value = (
                current_value
                if any(o["value"] == current_value for o in options)
                else options[0]["value"]
            )
            return options, f"{len(options)} models available", new_value
        except Exception as e:
            logger.error(f"Error fetching NVIDIA NIM models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        Output("chat-override-custom-model-div", "style"),
        Input("chat-override-model", "value"),
    )
    def toggle_chat_override_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    @app.callback(
        Output("relation-verifier-custom-model-div", "style"),
        Input("relation-verifier-model", "value"),
    )
    def toggle_relation_verifier_custom_model_input(selected_model):
        if selected_model == "custom":
            return {"display": "block", "marginTop": "10px"}
        return {"display": "none"}

    def _fetch_models_for_provider(provider, api_key, base_url):
        """Return (models, error_message). Exactly one is populated."""
        provider = (provider or "openai").strip().lower()
        try:
            if provider == "openai":
                return llm_client.get_openai_models(api_key or ""), None
            if provider == "google":
                return llm_client.get_gemini_models(api_key or ""), None
            if provider == "groq":
                return llm_client.get_groq_models(api_key or ""), None
            if provider == "anthropic":
                return llm_client.get_anthropic_models(api_key or ""), None
            if provider == "openrouter":
                return llm_client.get_openrouter_models(api_key or ""), None
            if provider == "nvidia":
                if not api_key:
                    return None, "⚠️ Enter an API key first"
                nim_url = (base_url or NVIDIA_NIM_BASE_URL).rstrip("/")
                resp = requests.get(
                    f"{nim_url}/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=10,
                )
                resp.raise_for_status()
                return [m["id"] for m in resp.json().get("data", []) if m.get("id")], None
            if provider == "local":
                base = (base_url or "").strip().rstrip("/")
                if not base:
                    return None, "⚠️ Enter Local base URL first"
                for url in (f"{base}/models", f"{base}/v1/models", f"{base}/api/tags"):
                    try:
                        resp = requests.get(url, timeout=5)
                    except Exception:
                        continue
                    if resp.status_code != 200:
                        continue
                    payload = resp.json() if resp.content else {}
                    if url.endswith("/api/tags"):
                        models = [m.get("name") for m in payload.get("models", []) if m.get("name")]
                    else:
                        models = [m.get("id") for m in payload.get("data", []) if m.get("id")]
                    if models:
                        return models, None
                return [], None
            return None, f"❌ Unknown provider: {provider}"
        except Exception as e:
            logger.error(
                f"Error fetching models for {provider}: {_sanitize_error_message(str(e))}"
            )
            return None, f"❌ {_sanitize_error_message(str(e))}"

    _MAIN_PROVIDER_FIELDS_STATES = [
        State("llm-provider-selector", "value"),
        State("openai-api-key-input", "value"),
        State("google-api-key-input", "value"),
        State("openrouter-api-key-input", "value"),
        State("nvidia-api-key-input", "value"),
        State("groq-api-key-input", "value"),
        State("anthropic-api-key-input", "value"),
        State("llm-base-url-input", "value"),
    ]

    def _main_provider_keys(openai_key, google_key, openrouter_key, nvidia_key, groq_key, anthropic_key):
        return {
            "openai": openai_key,
            "google": google_key,
            "openrouter": openrouter_key,
            "nvidia": nvidia_key,
            "groq": groq_key,
            "anthropic": anthropic_key,
        }

    @app.callback(
        [
            Output("chat-override-model", "options"),
            Output("chat-override-model-fetch-status", "children"),
            Output("chat-override-model", "value"),
        ],
        Input("refresh-chat-override-models-btn", "n_clicks"),
        [
            State("chat-override-provider", "value"),
            State("chat-override-api-key", "value"),
            State("chat-override-base-url", "value"),
            State("chat-override-model", "value"),
            *_MAIN_PROVIDER_FIELDS_STATES,
        ],
        prevent_initial_call=True,
    )
    def fetch_chat_override_models(
        n_clicks,
        provider,
        api_key,
        base_url,
        current_value,
        main_provider,
        openai_key,
        google_key,
        openrouter_key,
        nvidia_key,
        groq_key,
        anthropic_key,
        main_base_url,
    ):
        """One shared fetch button for the Chat Model Override dropdown, dispatching
        to whichever provider is currently selected (or the main provider, reusing
        its key, when left at "Same as main provider") -- mirrors the per-provider
        fetch_*_models callbacks above, but kept as a single callback since the
        override section intentionally uses one shared dropdown, not a per-provider
        UI block (see the compact-vs-full-UI tradeoff noted when this section was added).
        """
        if not n_clicks:
            raise dash.exceptions.PreventUpdate

        effective_provider, effective_key, effective_url = _resolve_effective_provider_key_url(
            provider,
            api_key,
            base_url,
            main_provider,
            _main_provider_keys(
                openai_key, google_key, openrouter_key, nvidia_key, groq_key, anthropic_key
            ),
            main_base_url,
        )
        models, error = _fetch_models_for_provider(effective_provider, effective_key, effective_url)
        if error:
            return no_update, error, no_update
        if not models:
            return no_update, "❌ No models found. Check the API key/URL above.", no_update

        options = [{"label": m, "value": m} for m in models]
        options.append({"label": "Custom...", "value": "custom"})
        new_value = current_value if current_value in models else models[0]
        return options, f"{len(models)} models available", new_value

    @app.callback(
        [
            Output("relation-verifier-model", "options"),
            Output("relation-verifier-model-fetch-status", "children"),
            Output("relation-verifier-model", "value"),
        ],
        Input("refresh-relation-verifier-models-btn", "n_clicks"),
        [
            State("relation-verifier-provider", "value"),
            State("relation-verifier-api-key", "value"),
            State("relation-verifier-base-url", "value"),
            State("relation-verifier-model", "value"),
            *_MAIN_PROVIDER_FIELDS_STATES,
        ],
        prevent_initial_call=True,
    )
    def fetch_relation_verifier_models(
        n_clicks,
        provider,
        api_key,
        base_url,
        current_value,
        main_provider,
        openai_key,
        google_key,
        openrouter_key,
        nvidia_key,
        groq_key,
        anthropic_key,
        main_base_url,
    ):
        """Same pattern as fetch_chat_override_models, for the Verifier Provider dropdown."""
        if not n_clicks:
            raise dash.exceptions.PreventUpdate

        effective_provider, effective_key, effective_url = _resolve_effective_provider_key_url(
            provider,
            api_key,
            base_url,
            main_provider,
            _main_provider_keys(
                openai_key, google_key, openrouter_key, nvidia_key, groq_key, anthropic_key
            ),
            main_base_url,
        )
        models, error = _fetch_models_for_provider(effective_provider, effective_key, effective_url)
        if error:
            return no_update, error, no_update
        if not models:
            return no_update, "❌ No models found. Check the API key/URL above.", no_update

        options = [{"label": m, "value": m} for m in models]
        options.append({"label": "Custom...", "value": "custom"})
        new_value = current_value if current_value in models else models[0]
        return options, f"{len(models)} models available", new_value

    def _selected_model_for_provider(
        provider,
        openai_model,
        openai_custom_model,
        google_model,
        openrouter_model,
        openrouter_custom_model,
        nvidia_model,
        groq_model,
        groq_custom_model,
        anthropic_model,
        anthropic_custom_model,
        llm_model,
    ):
        """Resolve custom model names for chat and relation verifier defaults."""
        provider = (provider or "openai").strip().lower()
        if provider == "openai":
            return (
                openai_custom_model.strip()
                if openai_model == "custom" and openai_custom_model
                else openai_model
            )
        if provider == "google":
            return google_model
        if provider == "openrouter":
            return (
                openrouter_custom_model.strip()
                if openrouter_model == "custom" and openrouter_custom_model
                else openrouter_model
            )
        if provider == "nvidia":
            return nvidia_model
        if provider == "groq":
            return (
                groq_custom_model.strip()
                if groq_model == "custom" and groq_custom_model
                else groq_model
            )
        if provider == "anthropic":
            return (
                anthropic_custom_model.strip()
                if anthropic_model == "custom" and anthropic_custom_model
                else anthropic_model
            )
        if provider == "local":
            return llm_model
        return None

    def _default_main_model_options(main_provider, override_provider, *model_fields):
        """Shared body for the two "default to main provider's model" sync
        callbacks below. Returns None to mean "leave the dropdown alone".
        """
        override_provider = (override_provider or "").strip().lower()
        main_provider_n = (main_provider or "openai").strip().lower()
        if override_provider and override_provider != main_provider_n:
            # A genuinely different provider is selected -- nothing to mirror.
            return None
        main_model = _selected_model_for_provider(main_provider, *model_fields)
        if not main_model:
            return None
        return [
            {"label": main_model, "value": main_model},
            {"label": "Custom...", "value": "custom"},
        ], main_model

    @app.callback(
        Output("chat-override-model", "options", allow_duplicate=True),
        Output("chat-override-model", "value", allow_duplicate=True),
        Input("chat-override-provider", "value"),
        Input("llm-provider-selector", "value"),
        [
            State("openai-model-selector", "value"),
            State("openai-custom-model-input", "value"),
            State("google-model-selector", "value"),
            State("openrouter-model-selector", "value"),
            State("openrouter-custom-model-input", "value"),
            State("nvidia-model-selector", "value"),
            State("groq-model-selector", "value"),
            State("groq-custom-model-input", "value"),
            State("anthropic-model-selector", "value"),
            State("anthropic-custom-model-input", "value"),
            State("llm-model-input", "value"),
        ],
        prevent_initial_call="initial_duplicate",
    )
    def sync_chat_override_model_default(override_provider, main_provider, *model_fields):
        """When "Chat Provider" is left at "Same as main provider" (its default),
        show the main LLM Configuration's currently selected model instead of a
        bare "Custom..." placeholder that gives no indication of what will
        actually be used -- `_resolve_chat_llm_client` already reuses the main
        model in this case; this just makes that visible.

        Only reacts to the *provider* dropdown, not to every keystroke in the
        main config or in this dropdown itself, so it can never clobber a model
        the user deliberately picked/typed here while staying on the same
        provider (e.g. same provider, cheaper build model vs. stronger chat
        model) -- it only resets to "mirror main" when the user actually
        (re)selects "Same as main provider".
        """
        result = _default_main_model_options(main_provider, override_provider, *model_fields)
        if result is None:
            raise dash.exceptions.PreventUpdate
        options, value = result
        return options, value

    @app.callback(
        Output("relation-verifier-model", "options", allow_duplicate=True),
        Output("relation-verifier-model", "value", allow_duplicate=True),
        Input("relation-verifier-provider", "value"),
        Input("llm-provider-selector", "value"),
        [
            State("openai-model-selector", "value"),
            State("openai-custom-model-input", "value"),
            State("google-model-selector", "value"),
            State("openrouter-model-selector", "value"),
            State("openrouter-custom-model-input", "value"),
            State("nvidia-model-selector", "value"),
            State("groq-model-selector", "value"),
            State("groq-custom-model-input", "value"),
            State("anthropic-model-selector", "value"),
            State("anthropic-custom-model-input", "value"),
            State("llm-model-input", "value"),
        ],
        prevent_initial_call="initial_duplicate",
    )
    def sync_relation_verifier_model_default(override_provider, main_provider, *model_fields):
        """Same behavior as sync_chat_override_model_default, for Verifier Provider
        -- notably relevant since relation-verification is enabled by default, so
        this is the first thing a new user sees rather than an opt-in section.
        """
        result = _default_main_model_options(main_provider, override_provider, *model_fields)
        if result is None:
            raise dash.exceptions.PreventUpdate
        options, value = result
        return options, value

    def _build_openai_model_options(api_key, current_options, current_value, auto=False):
        api_key = api_key or os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            return no_update, "⚠️ Enter API key first", no_update
        models = llm_client.get_openai_models(api_key)
        if not models:
            return no_update, "❌ No chat models found", no_update

        friendly_names = {
            "gpt-4o": "GPT-4o (Recommended)",
            "gpt-4o-mini": "GPT-4o Mini (Fast & Cheap)",
            "gpt-4.1": "GPT-4.1",
            "gpt-4.1-mini": "GPT-4.1 Mini",
            "o4-mini": "o4-mini (Reasoning)",
            "o3-mini": "o3-mini (Reasoning)",
            "gpt-4-turbo": "GPT-4 Turbo",
            "o1-preview": "o1-preview (Advanced Reasoning)",
            "o1-mini": "o1-mini",
            "gpt-3.5-turbo": "GPT-3.5 Turbo (Legacy)",
        }
        new_options = [{"label": friendly_names.get(m, m), "value": m} for m in models]
        new_options.append({"label": "Custom Model...", "value": "custom"})

        new_value = current_value
        if current_value not in models and current_value != "custom":
            new_value = "gpt-4o-mini" if "gpt-4o-mini" in models else models[0]

        status = f"{len(models)} models available"
        return new_options, status, new_value

    def _build_google_model_options(api_key, current_value, auto=False):
        api_key = (
            api_key
            or os.getenv("GEMINI_API_KEY", "").strip()
            or os.getenv("GOOGLE_API_KEY", "").strip()
        )
        if not api_key:
            return no_update, "⚠️ Enter Gemini API key first", no_update

        models = llm_client.get_gemini_models(api_key)
        if not models:
            return no_update, "❌ No Gemini models found", no_update

        new_options = [{"label": m, "value": m} for m in models]
        new_value = current_value
        if current_value not in models:
            new_value = models[0]
        status = f"{len(models)} Gemini models available"
        return new_options, status, new_value

    @app.callback(
        [
            Output("openai-model-selector", "options", allow_duplicate=True),
            Output("openai-model-fetch-status", "children", allow_duplicate=True),
            Output("openai-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-openai-models-btn", "n_clicks"),
        [
            State("openai-api-key-input", "value"),
            State("openai-model-selector", "options"),
            State("openai-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_openai_models(n_clicks, api_key, current_options, current_value):
        if not n_clicks:
            raise dash.exceptions.PreventUpdate
        try:
            return _build_openai_model_options(api_key, current_options, current_value, auto=False)
        except Exception as e:
            logger.error(f"Error fetching OpenAI models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ Fetch failed: {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        [
            Output("openai-model-selector", "options", allow_duplicate=True),
            Output("openai-model-fetch-status", "children", allow_duplicate=True),
            Output("openai-model-selector", "value", allow_duplicate=True),
        ],
        [
            Input("llm-provider-selector", "value"),
            Input("openai-api-key-input", "value"),
        ],
        [
            State("openai-model-selector", "options"),
            State("openai-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def auto_fetch_openai_models(provider, api_key, current_options, current_value):
        if provider != "openai":
            raise dash.exceptions.PreventUpdate
        api_key = api_key or os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key or not api_key.startswith("sk-"):
            raise dash.exceptions.PreventUpdate
        try:
            return _build_openai_model_options(api_key, current_options, current_value, auto=True)
        except Exception as e:
            logger.error(f"Error auto-fetching OpenAI models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ Auto-sync failed: {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        [
            Output("google-model-selector", "options", allow_duplicate=True),
            Output("google-model-fetch-status", "children", allow_duplicate=True),
            Output("google-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-google-models-btn", "n_clicks"),
        [
            State("google-api-key-input", "value"),
            State("google-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_google_models(n_clicks, api_key, current_value):
        if not n_clicks:
            raise dash.exceptions.PreventUpdate
        try:
            return _build_google_model_options(api_key, current_value, auto=False)
        except Exception as e:
            logger.error(f"Error fetching Gemini models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ Fetch failed: {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        [
            Output("google-model-selector", "options", allow_duplicate=True),
            Output("google-model-fetch-status", "children", allow_duplicate=True),
            Output("google-model-selector", "value", allow_duplicate=True),
        ],
        [
            Input("llm-provider-selector", "value"),
            Input("google-api-key-input", "value"),
        ],
        State("google-model-selector", "value"),
        prevent_initial_call=True,
    )
    def auto_fetch_google_models(provider, api_key, current_value):
        if provider != "google":
            raise dash.exceptions.PreventUpdate
        api_key = (
            api_key
            or os.getenv("GEMINI_API_KEY", "").strip()
            or os.getenv("GOOGLE_API_KEY", "").strip()
        )
        if not api_key:
            raise dash.exceptions.PreventUpdate
        try:
            return _build_google_model_options(api_key, current_value, auto=True)
        except Exception as e:
            logger.error(f"Error auto-fetching Gemini models: {_sanitize_error_message(str(e))}")
            return no_update, f"❌ Auto-sync failed: {_sanitize_error_message(str(e))}", no_update

    @app.callback(
        [
            Output("groq-model-selector", "options", allow_duplicate=True),
            Output("groq-model-fetch-status", "children", allow_duplicate=True),
            Output("groq-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-groq-models-btn", "n_clicks"),
        [
            State("groq-api-key-input", "value"),
            State("groq-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_groq_models(n_clicks, api_key, current_value):
        api_key = api_key or os.getenv("GROQ_API_KEY", "").strip()
        if not n_clicks or not api_key:
            return dash.no_update, "⚠️ Enter Groq API key first", dash.no_update
        try:
            models = llm_client.get_groq_models(api_key)
            if not models:
                return dash.no_update, "❌ No models found", dash.no_update
            new_options = [{"label": m, "value": m} for m in models]
            if not any(m == current_value for m in models):
                current_value = models[0] if models else dash.no_update
            return new_options, f"{len(models)} models available", current_value
        except Exception as e:
            logger.error(f"Error fetching Groq models: {_sanitize_error_message(str(e))}")
            return dash.no_update, "❌ Error: Could not connect", dash.no_update

    @app.callback(
        [
            Output("anthropic-model-selector", "options", allow_duplicate=True),
            Output("anthropic-model-fetch-status", "children", allow_duplicate=True),
            Output("anthropic-model-selector", "value", allow_duplicate=True),
        ],
        Input("refresh-anthropic-models-btn", "n_clicks"),
        [
            State("anthropic-api-key-input", "value"),
            State("anthropic-model-selector", "value"),
        ],
        prevent_initial_call=True,
    )
    def fetch_anthropic_models(n_clicks, api_key, current_value):
        api_key = api_key or os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not n_clicks:
            raise dash.exceptions.PreventUpdate
        try:
            models = llm_client.get_anthropic_models(api_key)
            if not models:
                return dash.no_update, "❌ No models found", dash.no_update
            new_options = [{"label": m, "value": m} for m in models]
            new_options.append({"label": "Custom Model...", "value": "custom"})
            new_value = current_value if any(m == current_value for m in models) else models[0]
            return new_options, f"{len(models)} models available", new_value
        except Exception as e:
            logger.error(f"Error fetching Anthropic models: {_sanitize_error_message(str(e))}")
            return dash.no_update, f"❌ Error: {_sanitize_error_message(str(e))}", dash.no_update
