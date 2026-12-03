"""Search panel "Mechanism focus": appended AND group and its too-few-results fallback."""

import asyncio

import netmedex.pubtator as pt


def test_with_and_without_mechanism_focus():
    q = '"Curcumin" AND ("colitis" OR "IBD")'
    focused = pt.with_mechanism_focus(q)
    assert focused == f"({q}) AND {pt.MECHANISM_FOCUS_CLAUSE}"
    assert pt.with_mechanism_focus(focused) == focused  # not appended twice
    assert pt.without_mechanism_focus(focused) == q
    assert pt.without_mechanism_focus(q) is None
    assert pt.with_mechanism_focus("") == ""


def _api(monkeypatch, counts: dict[str, int]):
    sent = []

    async def fake_search(query, sort, session=None):
        sent.append(query)
        return {"count": counts.get(query, 0), "page_size": 10, "total_pages": 0, "results": []}

    async def fake_page(query, page, sort, session=None):
        return {"results": []}

    monkeypatch.setattr(pt, "send_search_query", fake_search)
    monkeypatch.setattr(pt, "send_search_query_with_page", fake_page)
    api = pt.PubTatorAPI(query="x", max_articles=50)
    return api, sent


def test_too_few_focused_results_fall_back_to_the_base_query(monkeypatch):
    base = '"probiotics" AND "colitis"'
    focused = pt.with_mechanism_focus(base)
    api, sent = _api(monkeypatch, {focused: 5, base: 900})
    api.query = focused
    asyncio.run(api._handle_query_search(focused, session=None))
    assert sent[:2] == [focused, base]
    assert api.query == base


def test_enough_focused_results_keep_the_focus(monkeypatch):
    base = '"diet" AND "colorectal cancer"'
    focused = pt.with_mechanism_focus(base)
    api, sent = _api(monkeypatch, {focused: 300, base: 60000})
    api.query = focused
    asyncio.run(api._handle_query_search(focused, session=None))
    assert sent == [focused]
    assert api.query == focused


def test_switch_is_in_the_search_panel_and_wired_to_the_pipeline():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "webapp"
    assert 'id="mechanism-focus-toggle"' in (root / "components" / "sidebar.py").read_text(encoding="utf-8")
    pipeline = (root / "callbacks" / "pipeline.py").read_text(encoding="utf-8")
    assert 'State("mechanism-focus-toggle", "value")' in pipeline and "with_mechanism_focus(query)" in pipeline
