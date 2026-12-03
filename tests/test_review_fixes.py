from __future__ import annotations

import os
import pickle

import pytest


class _RunsCode:
    def __reduce__(self):
        return (os.system, ("true",))


def test_uploaded_pickle_referencing_other_classes_is_rejected_not_executed():
    """No fallback to plain pickle.loads: that would run the file's code."""
    from netmedex.graph import safe_load_graph_pickle

    with pytest.raises(pickle.UnpicklingError):
        safe_load_graph_pickle(pickle.dumps(_RunsCode()))


def test_load_graph_does_not_fall_back_to_unrestricted_pickle(tmp_path):
    from netmedex.graph import load_graph

    path = tmp_path / "G.pkl"
    path.write_bytes(pickle.dumps(_RunsCode()))
    with pytest.raises(pickle.UnpicklingError):
        load_graph(str(path))


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("show all miRNAs", "mirna"),  # "how" inside "show" used to block it
        ("Show all miRNAs in this network", "mirna"),
        ("列出所有miRNA", "mirna"),
        ("顯示所有 mRNA", "mrna"),
        ("list all mirna in bone", None),  # narrowed list -> retrieval
        ("列出所有與骨質疏鬆相關的miRNA", None),
        ("list all miRNAs that regulate NLRP3", None),
    ],
)
def test_entity_listing_detection(query, expected):
    from netmedex.chat import ChatSession

    session = ChatSession.__new__(ChatSession)
    assert session._detect_entity_listing_request(query) == expected


def test_suggested_questions_keep_leading_numbers_in_entity_names():
    from webapp.callbacks.chat_callbacks import parse_suggestions

    content = (
        "Answer.\n\n"
        "[Q1: 5-HT receptors mediate which downstream effects?]\n"
        "[Q2: 17β-estradiol and liver regeneration?]\n"
        "[Q3: 1. How does IL-6 drive fibrosis?]"
    )
    questions, _ = parse_suggestions(content, language="English")
    assert questions == [
        "5-HT receptors mediate which downstream effects",
        "17β-estradiol and liver regeneration",
        "How does IL-6 drive fibrosis",
    ]


def test_error_label_never_empty_in_unknown_locale():
    from webapp.chat_language import chat_label

    assert chat_label("error", "German")
    assert chat_label("context_error", "Portuguese")
    assert chat_label("semantic", "German") == ""  # optional notes are still omitted


def test_session_scope_signature_recorded_only_for_matching_scope(tmp_path, monkeypatch):
    from webapp.callbacks import chat_callbacks as cc
    from webapp.chat_scope import write_chat_scope

    graph = str(tmp_path / "G.pkl")
    monkeypatch.setitem(cc._sessions, graph, {"session": object()})

    write_chat_scope(graph)  # full network
    cc._mark_session_scope(graph, built_scope="full")
    assert cc._sessions[graph].get("scope_signature")

    write_chat_scope(graph, ["123"])  # a saved selection
    cc._mark_session_scope(graph, built_scope="full")
    assert "scope_signature" not in cc._sessions[graph]  # first question rebuilds it

    cc._mark_session_scope(graph)
    assert cc._sessions[graph].get("scope_signature")
