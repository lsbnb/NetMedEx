"""Search History: what each search was, so it can be reopened, re-run or deleted.

Every completed search or graph upload writes ``history.json`` into its session
directory. The browser keeps the list of its own sessions (signed tokens) in
localStorage, so a history entry can only open or delete the session it names.
Sessions with a history record are kept for ``NETMEDEX_HISTORY_RETENTION_DAYS``
(default 30) instead of the usual 24 hours.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path

from webapp.utils import (
    BASE_SAVEDIR,
    SessionPathError,
    _session_id_from_token,
    resolve_session_savepath,
)

logger = logging.getLogger(__name__)

META_FILE = "history.json"
MAX_HISTORY = 30
# Search-form fields restored by Re-run (component id -> meta key).
RERUN_FIELDS = {
    "api-toggle-items": "source",
    "input-type-selection": "input_type",
    "sort-toggle-methods": "sort_by",
    "max-articles": "max_articles",
    "edge-method": "edge_method",
    "weighting-method": "weighting_method",
    "node-type": "node_type",
    "ai-search-toggle": "ai_search",
    "semantic-threshold": "semantic_threshold",
    "max-edges": "max_edges",
}


def retention_seconds() -> float:
    try:
        days = float(os.getenv("NETMEDEX_HISTORY_RETENTION_DAYS", "30"))
    except ValueError:
        days = 30.0
    return max(days, 1.0) * 24 * 3600


def write_session_meta(savepath: dict, **fields) -> None:
    """Record a finished search next to its graph (never fails the search)."""
    try:
        path = Path(savepath["graph"]).parent / META_FILE
        meta = {k: v for k, v in fields.items() if v is not None}
        meta["created"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        path.write_text(json.dumps(meta, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception as exc:  # pragma: no cover - logging only
        logger.warning("Could not write search history record: %s", exc)


def read_session_meta(token) -> tuple[dict | None, bool]:
    """(meta, graph_available) for a signed session token."""
    try:
        savepath = resolve_session_savepath(token)
    except SessionPathError:
        return None, False
    graph = Path(savepath["graph"])
    meta_path = graph.parent / META_FILE
    meta = None
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
    return meta, graph.exists()


def delete_session(token) -> bool:
    """Delete the session directory a signed token names."""
    try:
        session_id = _session_id_from_token(token)
    except SessionPathError:
        return False
    target = (BASE_SAVEDIR / session_id).resolve()
    if target.parent != BASE_SAVEDIR.resolve() or not target.is_dir():
        return False
    # A preloaded graph is a symlink in the session dir; rmtree removes the link only.
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()


def has_history_record(session_dir: Path) -> bool:
    return (session_dir / META_FILE).exists()
