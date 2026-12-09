"""Hops extracted from one sentence must be marked as one observation, not N.

PubTator emits a relation per entity pair found in a sentence, so a sentence naming k
entities turns into up to k*(k-1)/2 graph edges. Without a marker the prompt reads them
as k independent findings (observed on the AD/miRNA pool, PMID:37686720).
"""

import networkx as nx
import pytest

from netmedex.chat import (
    _SHARED_SENTENCE_ANCHOR,
    _with_shared_sentence_rule,
)
from netmedex.graph_rag import GraphRetriever

SHARED = (
    "Circulating levels of let-7g-5p, miR-107, and miR-144-3p were associated with "
    "overall diet quality in mild cognitive impairment patients."
)
OTHER = "Acitretin induces the expression of the ADAM 10 gene."


@pytest.fixture(autouse=True)
def _marker_on(monkeypatch):
    monkeypatch.setenv("NETMEDEX_ENABLE_SHARED_SENTENCE", "1")


def _add(graph, node_id):
    graph.add_node(node_id, name=node_id, type="Gene", pmids=set())


def _edge(graph, u, v, pmid, quote):
    graph.add_edge(
        u,
        v,
        edge_weight=1.0,
        relations={pmid: {"associated_with"}},
        evidences={pmid: {"associated_with": quote}},
        confidences={pmid: {"associated_with": 0.95}},
    )


def _context_for_shared_sentence_graph():
    graph = nx.Graph()
    for node_id in ("mci", "let-7g-5p", "mir-107", "mir-144-3p", "adam10"):
        _add(graph, node_id)
    for target in ("let-7g-5p", "mir-107", "mir-144-3p"):
        _edge(graph, "mci", target, "37686720", SHARED)
    _edge(graph, "mci", "adam10", "37212107", OTHER)

    context, _paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["mci"], query="miRNA and cognitive impairment", max_hops=1
    )
    return context


def test_hops_from_one_sentence_are_grouped_with_their_count():
    context = _context_for_shared_sentence_graph()

    marker = "{SAME-SENTENCE: S1; 3 edges from this one sentence}"
    assert context.count(marker) == 3


def test_a_hop_with_its_own_sentence_is_left_unmarked():
    context = _context_for_shared_sentence_graph()

    adam_line = next(line for line in context.splitlines() if "adam10" in line)
    assert "SAME-SENTENCE" not in adam_line


def test_one_edge_repeated_across_paths_is_not_a_shared_sentence_group():
    # mid-a is the only edge carrying this sentence; with max_hops=2 it sits on several
    # ranked paths (a, a->b, a->c). Repeats of one edge are one hop, not a group.
    graph = nx.Graph()
    for node_id in ("mid", "a", "b", "c"):
        _add(graph, node_id)
    _edge(graph, "mid", "a", "1", SHARED)
    _edge(graph, "a", "b", "2", OTHER)
    _edge(graph, "a", "c", "3", "c is associated with a in another study.")

    context, _paths = GraphRetriever(graph).get_subgraph_context_with_paths(
        ["mid"], query="mid", max_hops=2
    )

    assert context.count('quote=Circulating levels') >= 2  # the edge really is repeated
    assert "SAME-SENTENCE" not in context


def test_internal_placeholder_never_reaches_the_prompt():
    context = _context_for_shared_sentence_graph()

    assert "SENTREF" not in context


def test_fingerprint_ignores_case_and_punctuation_but_not_the_pmid():
    fingerprint = GraphRetriever._sentence_fingerprint

    assert fingerprint("1", SHARED) == fingerprint("1", SHARED.upper().replace(",", " ,"))
    assert fingerprint("1", SHARED) != fingerprint("2", SHARED)
    # A quote-less hop stays ungrouped rather than joining every other quote-less hop.
    assert fingerprint("1", "") is None
    assert fingerprint(None, SHARED) is None


def test_marker_is_off_by_default(monkeypatch):
    monkeypatch.delenv("NETMEDEX_ENABLE_SHARED_SENTENCE", raising=False)

    context = _context_for_shared_sentence_graph()

    assert "SAME-SENTENCE" not in context
    assert "SENTREF" not in context


def test_prompt_rule_lands_under_the_co_occurrence_principle_once():
    prompt = "intro\n" + _SHARED_SENTENCE_ANCHOR + "\n3. next principle"

    updated = _with_shared_sentence_rule(prompt)

    assert updated.count("Shared-sentence hops count once") == 1
    assert updated.index("Shared-sentence hops") > updated.index(_SHARED_SENTENCE_ANCHOR)
    assert updated.index("Shared-sentence hops") < updated.index("3. next principle")
    # A prompt without the anchor (e.g. a localized local-model prompt) is left untouched.
    assert _with_shared_sentence_rule("no anchor here") == "no anchor here"


def test_product_system_prompt_still_contains_the_anchor_exactly_once():
    # If the co-occurrence principle is ever reworded, the rule would silently stop being
    # injected; this pins the anchor to the real system prompt.
    from netmedex.chat import ChatSession

    session = ChatSession(rag_system=None, llm_client=None)

    assert session.system_prompt.count(_SHARED_SENTENCE_ANCHOR) == 1
    assert "Shared-sentence hops" not in session.system_prompt  # opt-in only
