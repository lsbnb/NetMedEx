from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import shutil
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from dotenv import load_dotenv

load_dotenv()

BASE_SAVEDIR = (
    Path(__file__).resolve().parents[1] / "webapp-temp"
    if (base_savedir := os.getenv("SAVEDIR")) is None
    else Path(base_savedir)
)
MAX_ARTICLES = 1000
DATA_FILENAME = {
    "graph": "G.pkl",
    "xgmml": "output.xgmml",
    "html": "output.html",
    "pubtator": "output.pubtator",
    "biocjson": "output.biocjson",
    "edge_info": "output.csv",
    "ris": "citations.ris",
}
_SESSION_SECRET = os.getenv("NETMEDEX_SESSION_SECRET")
if not _SESSION_SECRET:
    secret_file = BASE_SAVEDIR / ".session_secret"
    try:
        if secret_file.exists():
            _SESSION_SECRET = secret_file.read_text(encoding="utf-8").strip()
        if not _SESSION_SECRET:
            _SESSION_SECRET = secrets.token_hex(32)
            BASE_SAVEDIR.mkdir(parents=True, exist_ok=True)
            # Owner-only: anyone who can read the secret can forge session tokens.
            fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(_SESSION_SECRET)
    except Exception:
        _SESSION_SECRET = secrets.token_hex(32)
    os.environ["NETMEDEX_SESSION_SECRET"] = _SESSION_SECRET


class SessionPathError(ValueError):
    """Raised when browser-provided session data cannot be trusted."""


def _validate_session_id(session_id: str) -> str:
    try:
        return str(UUID(str(session_id)))
    except (TypeError, ValueError) as exc:
        raise SessionPathError("Invalid session id") from exc


def _session_signature(session_id: str) -> str:
    return hmac.new(
        _SESSION_SECRET.encode("utf-8"),
        session_id.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def make_session_token(session_id: str) -> str:
    """Create a signed browser token for a server-side session directory."""
    session_id = _validate_session_id(session_id)
    return f"{session_id}.{_session_signature(session_id)}"


def _session_id_from_token(token: str) -> str:
    try:
        session_id, supplied_sig = str(token).rsplit(".", 1)
    except ValueError as exc:
        raise SessionPathError("Invalid session token") from exc

    session_id = _validate_session_id(session_id)
    expected_sig = _session_signature(session_id)
    # No exception for sessions that exist on disk: that would accept any token
    # naming a known session id. Tokens survive restarts because the secret is
    # persisted in BASE_SAVEDIR/.session_secret.
    if not hmac.compare_digest(supplied_sig, expected_sig):
        raise SessionPathError("Invalid session token signature")
    return session_id


def _legacy_session_id_from_savepath(savepath: dict) -> str:
    """Accept old path dictionaries only when explicitly enabled for migration."""
    if os.getenv("ALLOW_LEGACY_SESSION_PATH_STORE", "false").lower() not in {
        "1",
        "true",
        "yes",
    }:
        raise SessionPathError("Legacy session path dictionaries are disabled")

    graph_path = savepath.get("graph")
    if not graph_path:
        raise SessionPathError("Missing graph path")

    base = BASE_SAVEDIR.resolve()
    try:
        rel = Path(graph_path).resolve(strict=False).relative_to(base)
    except ValueError as exc:
        raise SessionPathError("Session path escapes save directory") from exc
    if len(rel.parts) < 2:
        raise SessionPathError("Invalid session path")
    session_id = _validate_session_id(rel.parts[0])
    expected = get_data_savepath(session_id, create=False)
    for key, value in savepath.items():
        if key not in expected:
            raise SessionPathError("Unexpected session path key")
        if Path(value).resolve(strict=False) != Path(expected[key]).resolve(strict=False):
            raise SessionPathError("Session path does not match expected layout")
    return session_id


def resolve_session_savepath(session_data, *, create: bool = False) -> dict[str, str]:
    """Resolve signed browser session data into trusted server-side file paths."""
    if not session_data:
        raise SessionPathError("Missing session data")
    if isinstance(session_data, str):
        session_id = _session_id_from_token(session_data)
    elif isinstance(session_data, dict):
        # Newer clients may send an object wrapper; old path dictionaries require opt-in.
        token = session_data.get("token")
        if token:
            session_id = _session_id_from_token(token)
        else:
            session_id = _legacy_session_id_from_savepath(session_data)
    else:
        raise SessionPathError("Unsupported session data")
    return get_data_savepath(session_id, create=create)


visibility = SimpleNamespace(visible={"visibility": "visible"}, hidden={"visibility": "hidden"})

# cy-graph-container's style is written by several backend callbacks *and* by a
# clientside callback (webapp/callbacks/graph_update.py) that reacts to the
# submit button's disabled state. Dash replaces the whole inline style object on
# each write, so a writer that omits "height" clears whatever height another
# writer just set. If that happens right as the Cytoscape "cy" component's
# elements are populated, the container can momentarily have no height, which
# crashes dash-cytoscape's internal relocate/fit logic and leaves the graph
# panel blank. Every backend writer must use these exact dicts so no write can
# clobber the other's height.
cy_container_visibility = SimpleNamespace(
    visible={"visibility": "visible", "height": "800px"},
    hidden={
        "visibility": "hidden",
        "height": "0px",
        "minHeight": "0px",
        "maxHeight": "0px",
        "flex": "0 0 0px",
        "overflow": "hidden",
    },
)
display = SimpleNamespace(
    block={"display": "block"},
    none={"display": "none"},
    hidden_panel={
        "position": "absolute",
        "top": "-9999px",
        "left": "-9999px",
        "visibility": "hidden",
        "height": "0px",
        "width": "100%",
        "overflow": "hidden",
    },
)

CYTO_STYLESHEET = [
    {
        "selector": "core",
        "style": {
            "selection-box-color": "#FF0000",
            "selection-box-border-color": "#FF0000",
            "selection-box-opacity": "0.2",
        },
    },
    {
        "selector": "node",
        "style": {
            "text-valign": "bottom",
            "text-halign": "center",
            "text-margin-y": 5,
            "label": "data(label)",
            "shape": "data(shape)",
            "color": "data(label_color)",
            "background-color": "data(color)",
            "width": "data(node_size)",
            "height": "data(node_size)",
            "font-size": "12px",
            "text-wrap": "wrap",
            "text-max-width": "110px",
            "text-outline-color": "#ffffff",
            "text-outline-width": "2px",
            "text-outline-opacity": 0.85,
            "min-zoomed-font-size": 7,
        },
    },
    {
        # Question-focus anchors: entities named in the user's question.
        "selector": "node[?is_anchor]",
        "style": {
            "border-width": 4,
            "border-color": "#f59e0b",
            "border-opacity": 1,
            "font-weight": "bold",
            "z-index": 20,
        },
    },
    {
        "selector": ":parent",
        "style": {
            "background-opacity": 0.3,
        },
    },
    {
        "selector": "edge",
        "style": {
            "width": "data(weight)",
            "curve-style": "bezier",
            "control-point-step-size": 28,
            "line-opacity": 0.62,
            "label": "data(relation_display)",
            "font-size": "10px",
            "font-weight": "bold",
            "text-background-color": "#ffffff",
            "text-background-opacity": 0.85,
            "text-background-padding": "2px",
            "text-background-shape": "roundrectangle",
            "color": "#1e293b",
            "text-rotation": "autorotate",
            "min-zoomed-font-size": 10,
        },
    },
    {
        "selector": "edge[is_directional]",
        "style": {
            "curve-style": "bezier",
            "target-arrow-shape": "triangle",
            "target-arrow-color": "#999",
            "arrow-scale": 1.2,
        },
    },
    {
        "selector": ".top-center",
        "style": {
            "text-valign": "top",
            "text-halign": "center",
            "font-size": "36px",
            "font-weight": "bold",
            "text-outline-color": "#ffffff",
            "text-outline-width": "2px",
            "text-outline-opacity": "0.8",
        },
    },
    {
        "selector": "edge[edge_type = 'node'], edge[primary_relation = 'co-mention'], edge[primary_relation = 'co_mention']",
        "style": {
            "line-color": "#6c757d",
            "target-arrow-color": "#6c757d",
            "source-arrow-color": "#6c757d",
            "line-style": "dashed",
            "line-dash-pattern": [6, 3],
            "line-opacity": 0.38,
        },
    },
    {
        "selector": "edge[primary_relation = 'no_effect']",
        "style": {
            "line-color": "#94a3b8",
            "target-arrow-color": "#94a3b8",
            "source-arrow-color": "#94a3b8",
            "target-arrow-shape": "none",
            "line-style": "dotted",
            "line-opacity": 0.55,
        },
    },
    {
        "selector": "edge[primary_relation = 'associated_with'], edge[primary_relation = 'related_to'], edge[primary_relation = 'correlates_with'], edge[primary_relation = 'correlated_with'], edge[primary_relation = 'interacts_with'], edge[primary_relation = 'interacts'], edge[primary_relation = 'binds_to'], edge[primary_relation = 'co_occurs_with'], edge[primary_relation = 'co_occurs'], edge[primary_relation = 'co-occurs'], edge[primary_relation = 'complex_with'], edge[primary_relation = 'complexes_with'], edge[primary_relation = 'homolog_to']",
        "style": {
            "line-color": "#b85000",
            "target-arrow-color": "#b85000",
            "source-arrow-color": "#b85000",
        },
    },
    {
        "selector": "edge[primary_relation = 'regulates'], edge[primary_relation = 'modulates'], edge[primary_relation = 'modifies'], edge[primary_relation = 'targets'], edge[primary_relation = 'expresses'], edge[primary_relation = 'affects'], edge[primary_relation = 'controls'], edge[primary_relation = 'mediates'], edge[primary_relation = 'influences'], edge[primary_relation = 'alters'], edge[primary_relation = 'changes'], edge[primary_relation = 'phosphorylates'], edge[primary_relation = 'methylates'], edge[primary_relation = 'acetylates'], edge[primary_relation = 'ubiquitinates'], edge[primary_relation = 'metabolizes'], edge[primary_relation = 'synthesizes'], edge[primary_relation = 'degrades'], edge[primary_relation = 'catalyzes'], edge[primary_relation = 'transcribes'], edge[primary_relation = 'translates'], edge[primary_relation = 'carries']",
        "style": {
            "line-color": "#0d6efd",
            "target-arrow-color": "#0d6efd",
            "source-arrow-color": "#0d6efd",
        },
    },
    {
        "selector": "edge[primary_relation = 'treats'], edge[primary_relation = 'cures'], edge[primary_relation = 'ameliorates'], edge[primary_relation = 'alleviates'], edge[primary_relation = 'relieves'], edge[primary_relation = 'therapeutic'], edge[primary_relation = 'causes'], edge[primary_relation = 'leads_to'], edge[primary_relation = 'results_in']",
        "style": {
            "line-color": "#6f42c1",
            "target-arrow-color": "#6f42c1",
            "source-arrow-color": "#6f42c1",
        },
    },
    {
        "selector": "edge[primary_relation = 'activates'], edge[primary_relation = 'increases'], edge[primary_relation = 'upregulates'], edge[primary_relation = 'induces'], edge[primary_relation = 'enhances'], edge[primary_relation = 'promotes'], edge[primary_relation = 'stimulates'], edge[primary_relation = 'triggers'], edge[primary_relation = 'accelerates']",
        "style": {
            "line-color": "#28a745",
            "target-arrow-color": "#28a745",
            "source-arrow-color": "#28a745",
        },
    },
    {
        "selector": "edge[primary_relation = 'inhibits'], edge[primary_relation = 'decreases'], edge[primary_relation = 'downregulates'], edge[primary_relation = 'suppresses'], edge[primary_relation = 'represses'], edge[primary_relation = 'blocks'], edge[primary_relation = 'attenuates'], edge[primary_relation = 'reduces'], edge[primary_relation = 'prevents'], edge[primary_relation = 'reverses'], edge[primary_relation = 'antagonizes']",
        "style": {
            "line-color": "#dc3545",
            "target-arrow-color": "#dc3545",
            "source-arrow-color": "#dc3545",
        },
    },
    {
        "selector": "edge[?is_directional][primary_relation = 'inhibits'], edge[?is_directional][primary_relation = 'decreases'], edge[?is_directional][primary_relation = 'downregulates'], edge[?is_directional][primary_relation = 'suppresses'], edge[?is_directional][primary_relation = 'represses'], edge[?is_directional][primary_relation = 'blocks'], edge[?is_directional][primary_relation = 'attenuates'], edge[?is_directional][primary_relation = 'reduces'], edge[?is_directional][primary_relation = 'prevents'], edge[?is_directional][primary_relation = 'reverses'], edge[?is_directional][primary_relation = 'antagonizes']",
        "style": {
            "target-arrow-shape": "tee",
            "arrow-scale": 1.35,
        },
    },
    {
        "selector": "edge.netmedex-edge-hover, edge:selected",
        "style": {
            "line-opacity": 1,
            "min-zoomed-font-size": 0,
            "label": "data(relation_display)",
            "font-size": "11px",
            "text-background-opacity": 0.95,
            "z-index": 9990,
        },
    },
    {
        "selector": ":selected",
        "style": {
            "overlay-color": "#0284c7",
            "overlay-opacity": 0.2,
            "overlay-padding": "5px",
        },
    },
]


def generate_session_id():
    return str(uuid4())


def get_data_savepath(session_id: str, *, create: bool = True):
    session_id = _validate_session_id(session_id)
    savepath = {}
    savedir = BASE_SAVEDIR / session_id
    if create:
        savedir.mkdir(parents=True, exist_ok=True)
    for file, filepath in DATA_FILENAME.items():
        savepath[file] = str(savedir / filepath)
    return savepath


def cleanup_tempdir():
    """
    Perform surgical cleanup of the temporary directory.
    Attempts to remove session folders older than 24 hours to preserve
    active sessions across server restarts.
    """
    # Only cleanup if we are NOT in debug/reloader mode.
    if os.getenv("FLASK_DEBUG") == "true":
        return

    if not BASE_SAVEDIR.exists():
        return

    import time

    current_time = time.time()
    retention_seconds = 24 * 3600  # 24 hours

    try:
        # If SAVEDIR is set explicitly, we assume managed persistence and skip auto-cleanup
        if os.getenv("SAVEDIR") is not None:
            return

        for item in BASE_SAVEDIR.iterdir():
            if item.is_dir():
                # Check modification time of the directory. Searches listed in a
                # browser's Search History are kept longer (webapp/search_history.py).
                mtime = item.stat().st_mtime
                keep = retention_seconds
                if (item / "history.json").exists():
                    from webapp.search_history import retention_seconds as history_retention

                    keep = history_retention()
                if (current_time - mtime) > keep:
                    print(f"Cleaning up old session directory: {item.name}")
                    shutil.rmtree(item, ignore_errors=True)
            elif item.is_file() and item.name != ".gitignore":
                # Remove loose files in tempdir
                item.unlink(missing_ok=True)

    except Exception as e:
        print(f"Warning during tempdir cleanup: {e}")
