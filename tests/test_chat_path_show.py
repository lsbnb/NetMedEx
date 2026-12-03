"""Paths named in a chat reply are matched to graph nodes and shown."""

import networkx as nx

from webapp.callbacks.chat_path_show import (
    _attach_standalone_nodes,
    _place,
    build_path_elements,
    link_steps,
    path_nodes,
    resolve_names,
    resolve_step,
    resolve_steps,
)


def _edge(G, u, v):
    G.add_edge(u, v, type="node", relations={"1": {"associate"}}, pmids={"1"},
               edge_width=1, source_id=u, weight=1.0)


def _graph():
    G = nx.Graph()
    G.add_node("C1", name="Resveratrol", type="Chemical")
    G.add_node("G1", name="SIRT1", type="Gene", aliases=["sirtuin-1"])
    G.add_node("G1m", name="SIRT1", type="Gene")  # mouse ortholog, fewer links
    G.add_node("M1", name="miR-134", type="Gene")
    G.add_node("D1", name="neuroinflammation", type="Disease")
    G.add_node("P1", name="osteoblast", type="CellType")
    _edge(G, "C1", "G1")
    _edge(G, "G1", "M1")
    _edge(G, "M1", "D1")
    _edge(G, "C1", "G1m")
    _edge(G, "D1", "P1")
    return G


def test_names_from_reply_text_are_matched():
    G = _graph()
    got = resolve_names(
        G, ["Resveratrol", "Sirtuin-1 (SIRT1)", "**miR-134**", "Neuroinflammation", "osteoblasts", "tau"], set()
    )
    assert got == ["C1", "G1", "M1", "D1", "P1", None]


def test_shown_node_wins_among_same_name_nodes():
    G = _graph()
    assert resolve_names(G, ["SIRT1"], {"G1m"}) == ["G1m"]
    assert resolve_names(G, ["SIRT1"], set()) == ["G1"]  # best connected


def test_unlinked_names_are_joined_through_the_graph():
    G = _graph()
    assert path_nodes(G, ["C1", None, "D1"]) == ["C1", "G1", "M1", "D1"]
    assert path_nodes(G, ["C1", "G1"]) == ["C1", "G1"]


def test_added_nodes_sit_next_to_the_path_and_link_to_shown_nodes():
    G = _graph()
    nodes = ["C1", "G1", "M1", "D1"]
    pos = _place(["M1"], nodes, {"G1": (100.0, 100.0), "D1": (500.0, 500.0)}, (0.0, 0.0))
    x, y = pos["M1"]
    assert abs(((x - 100) ** 2 + (y - 100) ** 2) ** 0.5 - 160) < 1e-6
    shown = {"C1": "n_c1", "G1": "n_g1", "D1": "n_d1"}
    els = build_path_elements(G, ["M1"], shown, pos)
    nodes_out = [e for e in els if "source" not in e["data"]]
    edges_out = [e for e in els if "source" in e["data"]]
    assert [e["data"]["raw_node_id"] for e in nodes_out] == ["M1"]
    assert len(edges_out) == 2  # M1-G1 and M1-D1, both to shown nodes


def test_translated_and_combined_steps_from_real_replies():
    G = _graph()
    _node = lambda n, name, t: G.add_node(n, name=name, type=t)  # noqa: E731
    _node("G2", "STAT3", "Gene")
    _node("G3", "interleukin-1beta", "Gene")
    _node("D2", "alzheimer's disease", "Disease")
    name = lambda ns: [G.nodes[n]["name"] for n in ns]  # noqa: E731
    assert name(resolve_step(G, "白藜蘆醇", set())) == ["Resveratrol"]
    assert name(resolve_step(G, "レスベラトロール–セレンナノ粒子", set())) == ["Resveratrol"]
    assert name(resolve_step(G, "SIRT1上昇／miR-134低下", set())) == ["SIRT1", "miR-134"]
    assert name(resolve_step(G, "STAT3／IL-1β", set())) == ["STAT3"]  # IL-1β: no alias here
    assert name(resolve_step(G, "阿茲海默症病理", set())) == ["alzheimer's disease"]
    assert resolve_step(G, "microRNA", set()) == []  # a category, not miR-134


def test_one_step_to_several_entities_links_each_edge():
    G = _graph()
    chains = link_steps(G, [["C1"], ["G1", "G1m"]])
    assert sorted(chains) == [["C1", "G1"], ["C1", "G1m"]]



def test_generic_category_expands_to_members_linked_to_the_path():
    """"microRNA" uses the same category mapping as chat retrieval and keeps the
    miRNAs that connect to the neighbouring steps."""
    G = _graph()
    G.add_node("M2", name="miR-21", type="Gene")  # a miRNA not linked to the path
    G.nodes["M1"]["pmids"] = {"1"}
    G.nodes["M2"]["pmids"] = {"1", "2", "3"}
    steps = resolve_steps(G, ["Neuroinflammation", "microRNA", "Resveratrol"], set())
    assert steps[1] == ["M1"]  # miR-134 links to neuroinflammation; miR-21 does not
    # Nothing linked: the most-cited members instead of nothing
    lone = resolve_steps(G, ["microRNA", "osteoblasts"], set())
    assert lone[0][0] == "M2"


def test_standalone_added_nodes_attach_and_place_next_to_subnetwork():
    G = nx.Graph()
    G.add_node("MET", name="metformin", type="Chemical")
    G.add_node("LET7B", name="let-7b", type="Gene")
    G.add_node("METTL3", name="METTL3", type="Gene")
    G.add_node("DNMT", name="dnmt3a/b", type="Gene")
    G.add_node("NKAP", name="NKAP", type="Gene")
    G.add_node("HNRNP", name="HNRNPA2B1", type="Gene")
    _edge(G, "MET", "LET7B")
    _edge(G, "LET7B", "METTL3")
    _edge(G, "METTL3", "DNMT")
    _edge(G, "LET7B", "NKAP")
    _edge(G, "LET7B", "HNRNP")

    shown = {"MET": "n_met", "LET7B": "n_let7b"}

    # 1. Single node NKAP attaches directly to let-7b and places near let-7b
    attached_nkap = _attach_standalone_nodes(G, [["NKAP"]], shown, active_raw_ids={"LET7B"})
    assert attached_nkap == [["LET7B", "NKAP"]]
    pos = _place(
        ["NKAP"],
        ["LET7B", "NKAP"],
        {"MET": (0.0, 0.0), "LET7B": (300.0, 200.0)},
        (900.0, 900.0),
        G=G,
    )
    nx_, ny_ = pos["NKAP"]
    assert abs(((nx_ - 300.0) ** 2 + (ny_ - 200.0) ** 2) ** 0.5 - 160.0) < 1e-6

    # 2. dnmt3a/b added before METTL3 bridges through METTL3 -> let-7b
    bridged_dnmt = _attach_standalone_nodes(G, [["DNMT"]], shown, active_raw_ids={"LET7B"})
    assert bridged_dnmt == [["LET7B", "METTL3", "DNMT"]]

    # 3. Entity-sync batch ('Add all') connects every node cleanly with len >= 2
    batch = _attach_standalone_nodes(
        G,
        [["METTL3"], ["DNMT"], ["NKAP"], ["HNRNP"]],
        shown,
        active_raw_ids={"LET7B"},
    )
    assert all(len(c) >= 2 for c in batch)
    assert any(set(c) == {"METTL3", "DNMT"} for c in batch)
    assert any(set(c) == {"LET7B", "NKAP"} for c in batch)
    assert any(set(c) == {"LET7B", "HNRNP"} for c in batch)
