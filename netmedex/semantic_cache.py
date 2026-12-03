"""Thread-safe SQLite persistent cache for LLM semantic relationship extraction.

Keyed by ``(pmid, content_hash, prompt_version, model_key)`` so 100-500 abstract
runs can reuse already-extracted PMIDs instantaneously across sessions and resume
cleanly if interrupted, without re-calling the LLM.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROMPT_CACHE_VERSION = "v2.3"
OUTPUT_SCHEMA_VERSION = "claim_v2"


def default_cache_path() -> Path:
    custom = os.getenv("NETMEDEX_SEMANTIC_CACHE_PATH", "").strip()
    if custom:
        return Path(custom)
    return Path.home() / ".cache" / "netmedex" / "semantic_re_v2.sqlite"


def compute_extraction_hash(
    title: str,
    abstract: str,
    entity_ids: list[str],
    confidence_threshold: float,
    verify_relations: bool,
    schema_version: str = OUTPUT_SCHEMA_VERSION,
) -> str:
    payload = json.dumps(
        {
            "title": (title or "").strip(),
            "abstract": (abstract or "").strip(),
            "entities": sorted(str(e) for e in entity_ids),
            "threshold": round(float(confidence_threshold), 3),
            "verify": bool(verify_relations),
            "schema_version": schema_version,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


class SemanticExtractionCache:
    """Thread-safe persistent SQLite cache for per-PMID semantic edges."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path is not None else default_cache_path()
        self._lock = threading.Lock()
        self._initialized = False
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_db()
        except Exception as exc:
            logger.warning("Semantic extraction cache disabled (%s): %s", self.db_path, exc)
            self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS semantic_re_cache (
                        pmid TEXT NOT NULL,
                        content_hash TEXT NOT NULL,
                        prompt_version TEXT NOT NULL,
                        model_key TEXT NOT NULL,
                        edges_json TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (pmid, content_hash, prompt_version, model_key)
                    )
                    """
                )
                conn.commit()
                self._initialized = True
            finally:
                conn.close()

    def get(
        self,
        pmid: str,
        content_hash: str,
        model_key: str,
        prompt_version: str = PROMPT_CACHE_VERSION,
    ) -> list[dict[str, Any]] | None:
        if not self._initialized:
            return None
        with self._lock:
            conn = None
            try:
                conn = self._connect()
                cur = conn.execute(
                    """
                    SELECT edges_json FROM semantic_re_cache
                    WHERE pmid = ? AND content_hash = ? AND prompt_version = ? AND model_key = ?
                    """,
                    (str(pmid), content_hash, prompt_version, model_key),
                )
                row = cur.fetchone()
                if not row:
                    return None
                data = json.loads(row[0])
                return data if isinstance(data, list) else None
            except Exception as exc:
                logger.debug("Semantic cache read error for PMID %s: %s", pmid, exc)
                return None
            finally:
                if conn is not None:
                    conn.close()

    def put(
        self,
        pmid: str,
        content_hash: str,
        model_key: str,
        edges: list[dict[str, Any]],
        prompt_version: str = PROMPT_CACHE_VERSION,
    ) -> None:
        if not self._initialized:
            return
        with self._lock:
            conn = None
            try:
                conn = self._connect()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO semantic_re_cache
                        (pmid, content_hash, prompt_version, model_key, edges_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(pmid),
                        content_hash,
                        prompt_version,
                        model_key,
                        json.dumps(edges, ensure_ascii=False),
                        time.time(),
                    ),
                )
                conn.commit()
            except Exception as exc:
                logger.debug("Semantic cache write error for PMID %s: %s", pmid, exc)
            finally:
                if conn is not None:
                    conn.close()

    def count(self) -> int:
        if not self._initialized:
            return 0
        with self._lock:
            conn = None
            try:
                conn = self._connect()
                cur = conn.execute("SELECT COUNT(*) FROM semantic_re_cache")
                row = cur.fetchone()
                return int(row[0]) if row else 0
            except Exception:
                return 0
            finally:
                if conn is not None:
                    conn.close()
