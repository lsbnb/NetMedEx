import pytest


@pytest.fixture(autouse=True)
def _no_pubtator_global_lookups(monkeypatch):
    """Chat may look up all-PubMed co-mention counts for selected paths (netmedex/pubtator_global.py);
    tests never reach NCBI unless a test opts back in."""
    monkeypatch.setenv("NETMEDEX_DISABLE_GLOBAL_COOCCURRENCE", "1")
