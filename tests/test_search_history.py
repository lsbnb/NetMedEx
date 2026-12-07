"""Search History: session records, deletion and retention."""

import os
import time

import pytest


@pytest.fixture()
def savedir(tmp_path, monkeypatch):
    import webapp.search_history as sh
    import webapp.utils as utils

    monkeypatch.setattr(utils, "BASE_SAVEDIR", tmp_path)
    monkeypatch.setattr(sh, "BASE_SAVEDIR", tmp_path)
    return tmp_path


def _session(savedir):
    from webapp.utils import generate_session_id, get_data_savepath, make_session_token

    sid = generate_session_id()
    savepath = get_data_savepath(sid)
    open(savepath["graph"], "wb").write(b"x")
    return sid, savepath, make_session_token(sid)


def test_record_read_and_delete(savedir):
    from webapp.search_history import delete_session, read_session_meta, write_session_meta

    sid, savepath, token = _session(savedir)
    write_session_meta(savepath, kind="search", query="icariin osteoporosis", max_articles=200,
                       stats={"articles": 133, "nodes": 443, "edges": 900}, label=None)
    meta, available = read_session_meta(token)
    assert available and meta["query"] == "icariin osteoporosis" and meta["max_articles"] == 200
    assert "label" not in meta and meta["created"]
    # A forged or tampered token can neither read nor delete.
    assert read_session_meta(sid + ".bad") == (None, False)
    assert not delete_session(sid + ".bad") and (savedir / sid).exists()
    assert delete_session(token) and not (savedir / sid).exists()
    assert read_session_meta(token) == (None, False)


def test_history_sessions_outlive_the_24h_cleanup(savedir, monkeypatch):
    from webapp.search_history import write_session_meta
    from webapp.utils import cleanup_tempdir

    monkeypatch.delenv("SAVEDIR", raising=False)
    monkeypatch.delenv("FLASK_DEBUG", raising=False)
    monkeypatch.setenv("NETMEDEX_HISTORY_RETENTION_DAYS", "30")
    old = time.time() - 3 * 24 * 3600
    kept_id, kept_path, _ = _session(savedir)
    write_session_meta(kept_path, kind="search", query="q")
    gone_id, _, _ = _session(savedir)
    for sid in (kept_id, gone_id):
        os.utime(savedir / sid, (old, old))
    cleanup_tempdir()
    assert (savedir / kept_id).exists() and not (savedir / gone_id).exists()


def test_store_normalises_old_query_strings():
    from webapp.callbacks.search_history import _entries, _entry_from_meta

    assert _entries(["covid pon1", {"token": "t"}, None]) == [{"query": "covid pon1"}, {"token": "t"}]
    e = _entry_from_meta("tok", {"kind": "search", "query": "q", "source": "api", "max_articles": 50})
    assert e["rerun"] == {"api-toggle-items": "api", "max-articles": 50}
    assert _entry_from_meta("tok", {"kind": "graph_file", "label": "g.pkl"})["rerun"] is None


def test_graph_file_and_joined_entries_with_query_can_rerun():
    from webapp.callbacks.search_history import _can_rerun_entry, _entry_from_meta

    pkl_with_q = _entry_from_meta(
        "tok1",
        {"kind": "graph_file", "query": "抗藥性肝癌與鐵死亡的關連", "label": "Graph file (.pkl)"},
    )
    pkl_no_q = _entry_from_meta("tok2", {"kind": "graph_file", "label": "g.pkl"})
    joined_with_q = _entry_from_meta(
        "tok3",
        {"kind": "joined", "query": "Integrated query", "edge_method": "semantic"},
    )
    blank_q = _entry_from_meta("tok4", {"kind": "graph_file", "query": "   "})

    assert _can_rerun_entry(pkl_with_q) is True
    assert _can_rerun_entry(joined_with_q) is True
    assert _can_rerun_entry(pkl_no_q) is False
    assert _can_rerun_entry(blank_q) is False
