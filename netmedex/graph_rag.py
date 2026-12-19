from __future__ import annotations

import logging
import os
import re
from collections import Counter
from itertools import islice

import networkx as nx

from netmedex.claim_verifier import relation_supported_by_text
from netmedex.community import CommunityDetector, GraphCommunity
from netmedex.edge_direction import edge_source_node
from netmedex.graph_schema import graph_schema_status
from netmedex.question_focus import is_generic_intermediate
from netmedex.relation_types import is_directional_relation, relation_polarity
from netmedex.utils import generate_stable_id

logger = logging.getLogger(__name__)


def _contains_word(text: str, phrase: str) -> bool:
    """`phrase` occurs in `text` as a whole word, optionally pluralised.

    Names are usually singular ("exosome") while questions are often plural
    ("exosomes"), so an "s"/"es" suffix still counts as the same word.
    """
    pattern = rf"(?<![a-z0-9]){re.escape(phrase)}(?:e?s)?(?![a-z0-9])"
    return re.search(pattern, text) is not None


class GraphRetriever:
    """
    Retrieves structured context from the knowledge graph for Hybrid RAG.
    """

    # Ontology Preference: Prioritize Genes and Diseases while ignoring non-biomedical noise.
    # "pathway" was previously listed here but nothing ever produces a node of that type -- removed.
    VALID_NODE_TYPES = {
        "gene", "disease", "chemical", "variant", "cellline",
        "biologicalprocess", "phenotype", "pathway", "cellularcomponent",
    }
    IGNORED_NODE_TYPES = {"species", "entity", "geographic area", "organism"}

    TYPE_WEIGHTS = {"gene": 1.2, "disease": 1.2, "chemical": 1.1, "variant": 1.1}
    NEGATIVE_RELATIONS = {
        "inhibits",
        "suppresses",
        "downregulates",
        "decreases",
        "prevents",
        "blocks",
        "ameliorates",
        "treats",
    }
    # ``treats`` describes an intervention/outcome relation, not a signed
    # biological influence that can safely be composed through another edge.
    # It remains valid as a direct one-hop retrieval fact, but a path such as
    # ``dysbiosis --decreases--> serotonin --treats--> bone disease`` must not
    # be promoted into a causal claim about dysbiosis and bone disease.
    # ``expresses`` and ``carries`` are directional but not causal: "cell X
    # expresses gene G" plus "G inhibits Y" does not mean X inhibits Y, and a
    # vesicle carrying a cargo does not itself act on the cargo's targets --
    # unless one paper reports both, e.g. "MSC exosomes deliver miR-17, which
    # suppresses TXNIP" (see SAME_PAPER_COMPOSABLE_RELATIONS).
    # Maps each relation to the label used in the gate reason.
    NON_COMPOSABLE_MULTI_HOP_RELATIONS = {
        "treats": "intervention",
        "expresses": "expression",
        "carries": "carrier",
    }
    # Composable after all when a paper stating the relation also reports the
    # next hop (the cargo's own effect).
    SAME_PAPER_COMPOSABLE_RELATIONS = {"carries"}

    # Strict whitelist & guardrails for Endpoint-Anchored Mode B off-canvas bridges
    # (2-hop A -> mid -> C where A, C are visible on canvas and mid is a specific
    # molecular/pathway mediator in the full KG).
    OFF_CANVAS_BRIDGE_TYPES = frozenset({
        "gene", "protein", "mirna", "lncrna", "ncrna",
        "chemical", "drug", "metabolite", "pathway",
    })
    OFF_CANVAS_BRIDGE_MAX_DEGREE = 20
    OFF_CANVAS_BRIDGE_LIMIT = 3
    OFF_CANVAS_BRIDGE_ARTIFACT_NAMES = frozenset({
        "release", "expression", "process", "activity", "signaling",
        "regulation", "pathway", "pathway signaling", "signal", "response",
        "function", "metabolism", "level", "levels", "activation",
        "inhibition", "production", "synthesis", "secretion", "transport",
        "binding", "interaction",
    })
    MULTILINGUAL_QUERY_ALIASES = (
        ("腎臟保護", " kidney protection "),
        ("肾脏保护", " kidney protection "),
        ("腎保護", " kidney protection "),
        ("肾保护", " kidney protection "),
        ("抑制劑", " inhibitor "),
        ("抑制剂", " inhibitor "),
        ("腎臟", " kidney "),
        ("肾脏", " kidney "),
    )

    DEFAULT_CLAIM_CONFIDENCE_THRESHOLD = 0.8

    # --- Shared-sentence (same-source) accounting ---------------------------------------
    # PubTator emits one relation per entity pair found in a sentence, so a single sentence
    # naming k entities becomes up to k*(k-1)/2 separate graph edges. Rendered as k*(k-1)/2
    # independent-looking hops with the same PMID, the prompt overstates how much evidence
    # exists: observed on the AD/miRNA pool where "Circulating levels of let-7g-5p, miR-107,
    # and miR-144-3p were associated with overall diet quality..." (PMID:37686720) produced
    # six hops from one in-silico association sentence. Distinct edges whose selected quote is
    # the same sentence are grouped and tagged so the model counts them once. The placeholder
    # carries the edge key too: one edge repeated across several ranked paths is the same hop,
    # not extra edges from the sentence, and must not inflate the group size.
    SENTENCE_GROUP_PLACEHOLDER = "{{SENTREF:%s:%s}}"
    _SENTENCE_PLACEHOLDER_RE = re.compile(r" ?\{\{SENTREF:([0-9a-f]+):([0-9a-f]+)\}\}")

    # --- Path specificity, cross-paper bridges and evidence weighting --------------------
    # Measured on the BioASQ v2 graphs (48 questions, 2026-11-27): 75% of traversal start
    # nodes were "background" entities mentioned in >= 25% of the articles (e.g. "eating
    # disorders" in an eating-disorder pool), 2-hop middles averaged 46% document frequency,
    # and only 0.85 cross-paper 2-hop bridges per question reached the selected paths.
    # Off by default; NETMEDEX_ENABLE_PATH_SPECIFICITY=1 turns all of the following on.
    BACKGROUND_DOC_FREQUENCY = 0.25  # node in >= 25% of articles: anchor only, not a start node
    SPECIFICITY_MIN_ARTICLES = 8  # below this, document frequency says nothing useful
    MIDDLE_SPECIFICITY_FLOOR = 0.5  # 2-hop score multiplier for a middle node in >= 50% of articles
    BRIDGE_LIMIT = 5  # slots among the selected paths reserved for cross-paper bridges
    BRIDGE_TAIL = 10  # cross-paper bridges kept past the top-k cut so they reach the gate
    RELATION_INTENT_BONUS = 0.03
    HUMAN_EVIDENCE_FACTOR = 1.05
    RECENT_EVIDENCE_FACTOR = 1.03
    RECENT_YEARS = 5
    # Question cue -> relation types that answer it (stage-1 relation-aware traversal).
    RELATION_INTENT_CUES = (
        (("treat", "therap", "drug for", "治療", "療效", "治疗", "疗效"),
         {"treats", "ameliorates", "prevents", "cures"}),
        (("target", "bind", "標靶", "靶向", "结合", "結合"),
         {"targets", "binds_to", "inhibits", "activates", "interacts_with"}),
        (("inhibit", "suppress", "block", "reduce", "decrease", "downregulat",
          "抑制", "阻斷", "降低", "减少", "減少"),
         {"inhibits", "suppresses", "blocks", "decreases", "downregulates", "represses", "prevents"}),
        (("activat", "induc", "increase", "promot", "upregulat", "enhanc", "stimulat",
          "活化", "誘導", "诱导", "增加", "促進", "促进"),
         {"activates", "induces", "increases", "promotes", "upregulates", "enhances", "stimulates"}),
        (("regulat", "modulat", "調控", "调控"),
         {"regulates", "upregulates", "downregulates", "activates", "inhibits", "increases", "decreases"}),
        (("cause", "risk", "lead to", "導致", "导致", "風險", "风险"),
         {"causes", "leads_to", "results_in", "triggers", "increases"}),
    )

    @staticmethod
    def _specificity_enabled() -> bool:
        """Off by default (opt in with NETMEDEX_ENABLE_PATH_SPECIFICITY=1). Measured on the 48
        BioASQ v2 questions (evaluation/nov2026/product_bridge_test, 2026-11-28): with the
        bridge-paper injection and support-count prompt it left P1 unchanged (+0.2 pp) and
        lowered citation support (-2.1 pp; -6.1 pp on cross-document questions), so the
        default product path keeps the previous behaviour. NETMEDEX_DISABLE_PATH_SPECIFICITY=1
        still forces it off."""
        on = {"1", "true", "yes"}
        if os.getenv("NETMEDEX_DISABLE_PATH_SPECIFICITY", "").strip().lower() in on:
            return False
        return os.getenv("NETMEDEX_ENABLE_PATH_SPECIFICITY", "").strip().lower() in on

    @staticmethod
    def _shared_sentence_enabled() -> bool:
        """Off by default (opt in with NETMEDEX_ENABLE_SHARED_SENTENCE=1) until measured:
        the analogous {SUPPORT: N papers} marker lowered citation support on BioASQ v2
        (product_bridge_test, 2026-11-28), so this one is held to the same standard
        (evaluation/nov2026/PREREGISTRATION_LADDER_ZH.md)."""
        on = {"1", "true", "yes"}
        return os.getenv("NETMEDEX_ENABLE_SHARED_SENTENCE", "").strip().lower() in on

    @staticmethod
    def _sentence_fingerprint(pmid: str | None, quote: str | None) -> str | None:
        """Stable key for "this hop was read off this sentence of this paper".

        Fingerprints the stored quote (not the 320-char rendering in the prompt), normalising
        whitespace, case and punctuation so that cosmetic differences between two edges
        extracted from the same sentence still collapse onto one key. Returns None when the
        hop carries no quote, leaving it ungrouped rather than grouping all quote-less hops.
        """
        if not pmid or not quote:
            return None
        normalized = re.sub(r"[^a-z0-9]+", " ", str(quote).lower()).strip()
        if not normalized:
            return None
        # Truncation-tolerant: compare the opening of the sentence, which the 320-char cap
        # always preserves, instead of the whole stored quote.
        return generate_stable_id(f"{pmid}|{normalized[:200]}")[:10]

    def _resolve_sentence_groups(self, text: str) -> str:
        """Replace per-hop sentence placeholders with ``{SAME-SENTENCE: ...}`` markers.

        Two-pass by necessity: whether a hop shares its source sentence is only known once
        every path in the context has been rendered, so ``_format_path`` writes a placeholder
        and this collapses them afterwards. A group of one is not shared evidence, so its
        placeholder is simply removed.
        """
        edges_by_sentence: dict[str, set[str]] = {}
        for sentence_key, edge_key in self._SENTENCE_PLACEHOLDER_RE.findall(text):
            edges_by_sentence.setdefault(sentence_key, set()).add(edge_key)
        labels: dict[str, str] = {}
        for sentence_key, edge_keys in edges_by_sentence.items():
            if len(edge_keys) > 1:
                labels[sentence_key] = f"S{len(labels) + 1}"

        def _replace(match: re.Match) -> str:
            sentence_key = match.group(1)
            label = labels.get(sentence_key)
            if label is None:
                return ""
            n_edges = len(edges_by_sentence[sentence_key])
            return f" {{SAME-SENTENCE: {label}; {n_edges} edges from this one sentence}}"

        return self._SENTENCE_PLACEHOLDER_RE.sub(_replace, text)

    def _document_frequencies(self) -> dict[str, float]:
        """Share of the graph's articles mentioning each node (empty for small graphs)."""
        cached = getattr(self, "_df_cache", None)
        if cached is not None:
            return cached
        n_docs = len(self.graph.graph.get("pmid_title") or {})
        if not n_docs:
            pmids: set[str] = set()
            for _, data in self.graph.nodes(data=True):
                pmids.update(str(p) for p in (data.get("pmids") or []))
            n_docs = len(pmids)
        frequencies: dict[str, float] = {}
        if n_docs >= self.SPECIFICITY_MIN_ARTICLES:
            for node_id, data in self.graph.nodes(data=True):
                count = data.get("num_articles")
                if not isinstance(count, int | float):
                    count = len(data.get("pmids") or [])
                frequencies[node_id] = min(1.0, float(count) / n_docs)
        self._df_cache = frequencies
        return frequencies

    def _is_background_node(self, node_id: str) -> bool:
        return self._document_frequencies().get(node_id, 0.0) >= self.BACKGROUND_DOC_FREQUENCY

    def _middle_specificity(self, node_id: str) -> float:
        """Score multiplier for a 2-hop middle node: 1.0 up to 10% of articles, falling linearly
        to MIDDLE_SPECIFICITY_FLOOR at 50% (a hub such as "patients" explains little)."""
        df = self._document_frequencies().get(node_id, 0.0)
        return max(self.MIDDLE_SPECIFICITY_FLOOR, min(1.0, 1.0 - (df - 0.1) * 1.25))

    def _edge_papers(self, u: str, v: str) -> set[str]:
        if not self.graph.has_edge(u, v):
            return set()
        data = self.graph.edges[u, v]
        relations = data.get("relations")
        if isinstance(relations, dict) and relations:
            return {str(p) for p in relations}
        return {str(p) for p in (data.get("pmids") or [])}

    @staticmethod
    def _pmid_relation_source_id(edge_data: dict, pmid: str, relation: str) -> str | None:
        """Resolve per-(PMID, relation) source_id from mechanism_events or claims."""
        pmid_str = str(pmid)
        rel_low = str(relation).casefold()
        mech_map = edge_data.get("mechanism_events")
        if isinstance(mech_map, dict):
            by_rel = mech_map.get(pmid_str) or mech_map.get(pmid)
            if isinstance(by_rel, dict):
                ev = by_rel.get(relation)
                if not isinstance(ev, dict):
                    ev = next(
                        (
                            v
                            for k, v in by_rel.items()
                            if str(k).casefold() == rel_low and isinstance(v, dict)
                        ),
                        None,
                    )
                if isinstance(ev, dict) and ev.get("source_id"):
                    return ev["source_id"]
        claims_map = edge_data.get("claims")
        if isinstance(claims_map, dict):
            claims_list = claims_map.get(pmid_str) or claims_map.get(pmid) or []
            if isinstance(claims_list, list):
                for cl in claims_list:
                    if (
                        isinstance(cl, dict)
                        and str(cl.get("relation", "")).casefold() == rel_low
                        and cl.get("source_id")
                    ):
                        return cl["source_id"]
        return None

    def _same_paper_composable(self, path: list[str], index: int, relation: str) -> bool:
        """Hop ``index`` (A --carries--> B) composes with the next hop (B --> C) when a
        paper stating the carry in the forward direction also reports a directional,
        composable forward B --> C relation. Symmetric co-occurrence or non-composable
        relations (e.g., expresses/treats/carries) on hop 2 do not compose."""
        if relation not in self.SAME_PAPER_COMPOSABLE_RELATIONS or index + 2 >= len(path):
            return False
        u, v, w = path[index], path[index + 1], path[index + 2]
        if not (self.graph.has_edge(u, v) and self.graph.has_edge(v, w)):
            return False
        edge_uv = self.graph.edges[u, v]
        edge_vw = self.graph.edges[v, w]
        relations_uv = edge_uv.get("relations")
        relations_vw = edge_vw.get("relations")
        if not (isinstance(relations_uv, dict) and isinstance(relations_vw, dict)):
            return False

        stating: set[str] = set()
        for pmid, rels in relations_uv.items():
            if not any(str(r).casefold() == relation for r in (rels or ())):
                continue
            pmid_str = str(pmid)
            src = edge_source_node(
                self.graph,
                u,
                v,
                edge_uv,
                source_id=self._pmid_relation_source_id(edge_uv, pmid_str, relation),
            )
            if src is not None and str(src) != str(u):
                continue
            stating.add(pmid_str)

        if not stating:
            return False

        for pmid in stating:
            rels_vw = relations_vw.get(pmid) or ()
            for r2 in rels_vw:
                r2_low = str(r2).casefold()
                if not is_directional_relation(r2_low):
                    continue
                if r2_low in self.NON_COMPOSABLE_MULTI_HOP_RELATIONS:
                    continue
                src2 = edge_source_node(
                    self.graph,
                    v,
                    w,
                    edge_vw,
                    source_id=self._pmid_relation_source_id(edge_vw, pmid, r2_low),
                )
                if src2 is None or str(src2) == str(v):
                    return True
        return False

    def _is_cross_paper_bridge(self, path: list[str]) -> bool:
        """A 2-hop path whose hops are reported by disjoint sets of papers: no single article
        states both hops, so the chain links findings across papers."""
        if len(path) != 3:
            return False
        first, second = self._edge_papers(path[0], path[1]), self._edge_papers(path[1], path[2])
        return bool(first and second and first.isdisjoint(second))

    @staticmethod
    def _edge_relation_types(edge_data: dict) -> set[str]:
        types: set[str] = set()
        relations = edge_data.get("relations")
        if isinstance(relations, dict):
            for value in relations.values():
                if isinstance(value, set | list | tuple):
                    types.update(str(t).casefold() for t in value)
                elif value:
                    types.add(str(value).casefold())
        return types

    @classmethod
    def _requested_relation_types(cls, query: str | None) -> set[str]:
        text = (query or "").casefold()
        requested: set[str] = set()
        for cues, relations in cls.RELATION_INTENT_CUES:
            if any(cue in text for cue in cues):
                requested |= relations
        return requested

    def _graph_latest_year(self) -> int | None:
        cached = getattr(self, "_latest_year_cache", "unset")
        if cached != "unset":
            return cached
        years = [self._pmid_year(p) for p in (self.graph.graph.get("pmid_metadata") or {})]
        years = [y for y in years if y]
        self._latest_year_cache = max(years) if years else None
        return self._latest_year_cache

    def _pmid_year(self, pmid: str) -> int | None:
        meta = (self.graph.graph.get("pmid_metadata") or {}).get(str(pmid)) or {}
        match = re.match(r"\s*(\d{4})", str(meta.get("date") or meta.get("year") or ""))
        return int(match.group(1)) if match else None

    def _edge_evidence_factor(self, edge_data: dict) -> float:
        """Stage-3 evidence weighting, a mild multiplier that never removes an edge: human
        evidence and recent evidence (when publication years are known) rank slightly higher.
        The number of supporting papers is already rewarded by score_edge_components."""
        factor = 1.0
        events = edge_data.get("mechanism_events") or {}
        if isinstance(events, dict) and any(
            str((event or {}).get("study_type") or "").casefold().startswith("human")
            for by_relation in events.values() if isinstance(by_relation, dict)
            for event in by_relation.values() if isinstance(event, dict)
        ):
            factor *= self.HUMAN_EVIDENCE_FACTOR
        latest = self._graph_latest_year()
        if latest:
            relations = edge_data.get("relations")
            papers = relations.keys() if isinstance(relations, dict) else (edge_data.get("pmids") or [])
            years = [y for y in (self._pmid_year(p) for p in papers) if y]
            if years and max(years) >= latest - self.RECENT_YEARS:
                factor *= self.RECENT_EVIDENCE_FACTOR
        return factor

    def __init__(
        self,
        graph: nx.Graph,
        node_rag=None,
        claim_confidence_threshold: float = DEFAULT_CLAIM_CONFIDENCE_THRESHOLD,
    ):
        """
        Initialize the Graph Retriever.

        Args:
            graph: The NetworkX graph containing the knowledge network.
            node_rag: Optional NodeRAG instance for semantic search.
        """
        self.graph = graph
        if not 0.0 <= float(claim_confidence_threshold) <= 1.0:
            raise ValueError("claim_confidence_threshold must be between 0 and 1")
        self.claim_confidence_threshold = float(claim_confidence_threshold)
        self.schema_status = graph_schema_status(graph)
        if self.schema_status["rebuild_required"]:
            logger.warning(
                "GraphRetriever received a stale frozen graph; Pathway/Process/Phenotype "
                "coverage is incomplete until rebuild: %s",
                ", ".join(self.schema_status["reasons"]),
            )
        self.node_rag = node_rag
        self.last_candidate_audit: list[dict] = []
        self._build_node_index()
        self.community_detector: CommunityDetector = CommunityDetector(self.graph)

    # Aliases shorter than this are not indexed: node-name matching is plain
    # substring containment, so a 1-2 character alias ("AD", "AR") would match
    # inside unrelated ordinary words. Mirrors the same floor already used by
    # PubTatorGraphBuilder.find_query_anchor_nodes.
    _MIN_ALIAS_INDEX_LENGTH = 3

    def _build_node_index(self):
        """Build a case-insensitive index of node names (and aliases) to IDs."""
        self.name_to_id = {}
        for node_id, data in self.graph.nodes(data=True):
            # Index the primary ID
            self.name_to_id[str(node_id).lower()] = node_id

            # Index the 'name' attribute if it exists. Same length floor as
            # aliases: NER noise leaves nodes named "a", "e" or "an", which as
            # substrings matched nearly every question and anchored spurious nodes.
            if "name" in data and data["name"]:
                key = str(data["name"]).lower()
                if len(key) >= self._MIN_ALIAS_INDEX_LENGTH:
                    self.name_to_id[key] = node_id

        # Second pass for aliases, so a primary name always wins a key collision.
        # A node's display name is whichever surface form the source text happened
        # to use ("miRNA-155"), while the standard form a user actually types
        # ("miR-155") often exists only as an alias -- indexing names alone made
        # such an entity unfindable, even though _extract_query_anchors below was
        # already alias-aware. Measured before this: a "miR-155" question retrieved
        # 0 of the 4 abstracts that discuss it.
        for node_id, data in self.graph.nodes(data=True):
            raw_aliases = data.get("aliases") or set()
            if isinstance(raw_aliases, str):
                raw_aliases = {raw_aliases}
            for alias in raw_aliases:
                if not alias:
                    continue
                key = str(alias).lower()
                if len(key) < self._MIN_ALIAS_INDEX_LENGTH or key in self.name_to_id:
                    continue
                self.name_to_id[key] = node_id

    def find_relevant_nodes(self, query: str) -> list[str]:
        """
        Identify nodes in the graph that are relevant to the user query.

        Strategy: Hybrid Search
        1. Exact/Substring matching (High precision)
        2. Vector Semantic matching (High recall) - via NodeRAG

        Args:
            query: User's natural language query.

        Returns:
            List of unique node IDs found in the query.
        """
        query_lower = query.lower()
        normalized_query = self._normalize_anchor_text(query)
        matched_nodes = set()

        # 1. Exact matching on whole words: a plain substring test let a short name
        # match inside an unrelated word ("ast" in "contrast", "alt" in "salt").
        sorted_names: list[str] = sorted(self.name_to_id.keys(), key=len, reverse=True)
        for name in sorted_names:
            if (name in query_lower and _contains_word(query_lower, name)) or (
                (normalized := self._normalize_anchor_text(name))
                and normalized in normalized_query
                and _contains_word(normalized_query, normalized)
            ):
                matched_nodes.add(self.name_to_id[name])

        # 1.5 Category Expansion for miRNA/microRNA and lncRNA.
        # Only for a *generic* family mention: "miRNA-155" names one entity and must
        # not expand to every miR-* node in the graph (see
        # mentions_category_generically), which would bury it among ~120 siblings.
        from netmedex.utils import (
            LNCRNA_QUERY_TRIGGERS,
            MIRNA_QUERY_TRIGGERS,
            is_lncrna_node,
            is_mirna_node,
            mentions_category_generically,
        )

        if mentions_category_generically(query, MIRNA_QUERY_TRIGGERS):
            for node_id, node_data in self.graph.nodes(data=True):
                if is_mirna_node(
                    node_data.get("name"),
                    aliases=node_data.get("aliases"),
                    node_type=node_data.get("type"),
                ):
                    matched_nodes.add(node_id)
        if mentions_category_generically(query, LNCRNA_QUERY_TRIGGERS):
            for node_id, node_data in self.graph.nodes(data=True):
                if is_lncrna_node(
                    node_data.get("name"),
                    aliases=node_data.get("aliases"),
                    node_type=node_data.get("type"),
                ):
                    matched_nodes.add(node_id)

        # 2. Semantic Vector Matching (if available)
        if self.node_rag:
            logger.info("Performing semantic node search...")
            # Use a threshold to avoid irrelevant matches
            semantic_hits = self.node_rag.search_nodes(query, top_k=5)
            for node_id, score, meta in semantic_hits:
                # Acceptance threshold (0.6 is a reasonable starting point for inverted L2)
                if score > 0.6:
                    matched_nodes.add(node_id)
                    logger.info(f"  + Semantic match: {meta.get('name')} (Score: {score:.2f})")

        return list(matched_nodes)

    def find_relevant_communities(
        self,
        query: str,
        matched_node_ids: list[str] | None = None,
        top_k: int = 2,
    ) -> list[tuple[GraphCommunity, float]]:
        """
        Identify top macro-level topological communities relevant to the user query.
        """
        return self.community_detector.match_communities(
            query=query, matched_node_ids=matched_node_ids, top_k=top_k
        )

    def get_macro_community_context(
        self,
        query: str | None = None,
        relevant_nodes: list[str] | None = None,
        top_k: int = 2,
    ) -> str:
        """
        Extract textual overview for top-ranked macro-level functional communities.
        """
        q = query or ""
        matched = self.find_relevant_communities(
            query=q, matched_node_ids=relevant_nodes, top_k=top_k
        )
        if not matched:
            return ""

        lines = ["### Macro-Level Functional Communities:"]
        for comm, score in matched:
            lines.append(
                f"- **[{comm.title}]** (Relevance: {score:.2f}, Nodes: {comm.node_count}, Edges: {comm.edge_count})"
            )
            hub_parts = []
            if comm.gene_hubs:
                hub_parts.append(f"Genes: {', '.join(comm.gene_hubs)}")
            if comm.disease_hubs:
                hub_parts.append(f"Diseases: {', '.join(comm.disease_hubs)}")
            if comm.drug_hubs:
                hub_parts.append(f"Chemicals/Drugs: {', '.join(comm.drug_hubs)}")
            if comm.phenotype_hubs:
                hub_parts.append(f"Phenotypes/Pathways: {', '.join(comm.phenotype_hubs)}")
            elif comm.top_hubs and not hub_parts:
                hub_parts.append(f"Top Hubs: {', '.join(comm.top_hubs)}")

            if hub_parts:
                lines.append(f"  - **Hub Entities**: {'; '.join(hub_parts)}")
            lines.append(f"  - **Functional Summary**: {comm.summary}")
            if comm.top_pmids:
                pmid_str = ", ".join(f"[PMID:{p}]" for p in comm.top_pmids[:3])
                lines.append(f"  - **Key PMIDs**: {pmid_str}")

        return "\n".join(lines)

    def get_subgraph_context(
        self, relevant_nodes: list[str], query: str | None = None, max_hops: int = 2
    ) -> str:
        """
        Extract textual context describing the subgraph relevant to the nodes.
        Thin wrapper around get_subgraph_context_with_paths() for backward compatibility.
        """
        text, _ = self.get_subgraph_context_with_paths(
            relevant_nodes, query=query, max_hops=max_hops
        )
        return text

    def get_subgraph_context_with_paths(
        self,
        relevant_nodes: list[str],
        query: str | None = None,
        max_hops: int = 2,
        allowed_nodes: set[str] | None = None,
        endpoint_nodes: set[str] | None = None,
    ) -> tuple[str, list[dict]]:
        """
        Extract textual context AND structured path data for 2-hop Graph RAG.

        Strategy: Hybrid Scoring 2.0
        Combines Topological NPMI + Semantic Confidence + Query Relevance.

        Args:
            relevant_nodes: List of starting node IDs.
            query: User's original query for semantic relevance scoring.
            max_hops: Maximum number of hops for pathfinding.
            allowed_nodes: Optional Mode A strict closed node set (all hops stay inside).
            endpoint_nodes: Optional Mode B endpoint-anchored set (start & end stay inside;
                strictly bounded 2-hop molecular/pathway bridges may traverse outside).

        Returns:
            Tuple of (formatted_text, structured_paths) where structured_paths is a list of dicts:
            [{"path": [id1, id2, id3], "names": [name1, name2, name3],
              "score": 0.72, "hop_count": 2}, ...]
        """
        self.last_candidate_audit = []
        if not relevant_nodes:
            return "No specific entities from the graph were found in the query.", []

        # Mode A (allowed_nodes) takes strict precedence over Mode B (endpoint_nodes).
        if allowed_nodes is not None:
            endpoint_nodes = None
        scope_nodes = allowed_nodes if allowed_nodes is not None else endpoint_nodes

        # Filter nodes to ensure they exist in the current graph (and stay inside
        # scope_nodes when strictly scoped or endpoint-anchored to the displayed subnetwork).
        valid_nodes = [
            n
            for n in relevant_nodes
            if self.graph.has_node(n) and (scope_nodes is None or n in scope_nodes)
        ]

        if not valid_nodes:
            return "Identified entities are not present in the current subnetwork.", []

        context_lines = []

        # The traversal already scores the full candidate set before truncation,
        # so retaining 60 records here does not add another semantic-search call.
        candidate_records = self._extract_top_k_paths(
            valid_nodes,
            query=query,
            max_hops=max_hops,
            top_k=60,
            include_anchor_details=True,
            allowed_nodes=allowed_nodes,
            endpoint_nodes=endpoint_nodes,
        )
        if not candidate_records:
            context_lines.append("[DIRECTIONAL MECHANISTIC EDGES: NO]")
            context_lines.append("[ZERO-TIER-A RESCUE: NOT AVAILABLE]")
            context_lines.append(
                "No significant relational paths could be found for the queried entities."
            )
        else:
            candidate_paths = [
                self._build_structured_path_entry(record, rank)
                for rank, record in enumerate(candidate_records, start=1)
            ]
            self.last_candidate_audit = candidate_paths
            if endpoint_nodes is not None:
                on_canvas_candidates = [
                    p for p in candidate_paths if not p.get("off_canvas_bridge")
                ]
                off_canvas_candidates = [
                    p for p in candidate_paths if p.get("off_canvas_bridge")
                ]
            else:
                on_canvas_candidates = candidate_paths
                off_canvas_candidates = []

            structured_paths, rescue_triggered, rescue_outcome = (
                self._select_gated_candidate_paths(
                    on_canvas_candidates,
                    bridge_limit=self.BRIDGE_LIMIT if self._specificity_enabled() else 0,
                )
            )

            selected_off_canvas: list[dict] = []
            if off_canvas_candidates:
                eligible_off_canvas: list[dict] = []
                for path in off_canvas_candidates:
                    if not path.get("claim_safe"):
                        continue
                    if not any(path.get("edge_is_directional") or []):
                        continue
                    node_ids = path.get("node_ids") or []
                    supports = path.get("edge_supports") or []
                    if len(node_ids) != 3 or len(supports) != 2:
                        continue
                    if any(
                        self._is_review_or_insilico_only_support(
                            self.graph.edges[node_ids[i], node_ids[i + 1]],
                            supports[i],
                        )
                        for i in range(2)
                        if self.graph.has_edge(node_ids[i], node_ids[i + 1])
                    ):
                        continue
                    eligible_off_canvas.append(path)

                eligible_off_canvas.sort(
                    key=lambda p: (
                        1 if p.get("cross_paper_bridge") else 0,
                        0 if all(p.get("edge_is_directional") or []) else 1,
                        -float(p.get("score", 0.0) or 0.0),
                        tuple(str(n) for n in (p.get("node_ids") or [])),
                    )
                )
                seen_mids: set[str] = set()
                for path in eligible_off_canvas:
                    mid_id = str(path["node_ids"][1])
                    if mid_id in seen_mids:
                        continue
                    seen_mids.add(mid_id)
                    path.setdefault("rescue_triggered", False)
                    path.setdefault("rescue_added", False)
                    path.setdefault("rescue_outcome", "off_canvas_bridge")
                    path.setdefault("diversity_added", False)
                    path.setdefault("bridge_added", False)
                    selected_off_canvas.append(path)
                    if len(selected_off_canvas) >= self.OFF_CANVAS_BRIDGE_LIMIT:
                        break
                if selected_off_canvas:
                    structured_paths = [*structured_paths, *selected_off_canvas]

            has_directional_edges = any(
                path["claim_safe"] and any(path["edge_is_directional"])
                for path in structured_paths
            )
            dir_flag = "YES" if has_directional_edges else "NO"
            # Root-cause visibility for Layer 3 quality: logs whether this turn even
            # has a directional edge to reason over, so degenerate/Layer-2-like Layer 3
            # output can be attributed to "no directional edges available" (usually an
            # edge_method=co-occurrence graph) vs. other causes (e.g. token truncation).
            logger.info(
                "Layer 3 directional-edge availability: %s (claim-safe paths=%d/%d candidates)",
                dir_flag,
                sum(1 for path in structured_paths if path["claim_safe"]),
                len(structured_paths),
            )
            rescue_flag = "YES" if rescue_triggered else "NO"
            context_lines.append("[DIRECTIONAL MECHANISTIC EDGES: NO]")
            context_lines.append(
                f"[ZERO-TIER-A RESCUE: {rescue_flag}; OUTCOME: {rescue_outcome}]"
            )
            context_lines.append(
                "[CLAIM-SAFE DIVERSITY EXPANSION: "
                f"{sum(bool(path.get('diversity_added')) for path in structured_paths)}]"
            )
            if selected_off_canvas:
                context_lines.append(
                    f"[OFF-CANVAS ENDPOINT-ANCHORED BRIDGES: {len(selected_off_canvas)}]"
                )
            context_lines.append(
                "Latent Network Mechanisms (ranked by Confidence+Topology+Query Anchors):"
            )
            for path in structured_paths:
                if path["retrieval_safe"]:
                    usage = "CLAIM-SAFE" if path["claim_safe"] else "RETRIEVAL-ONLY"
                    rescue_label = " RESCUED" if path["rescue_added"] else ""
                    diversity_label = " DIVERSITY" if path.get("diversity_added") else ""
                    bridge_label = (
                        "; CROSS-PAPER BRIDGE"
                        if path.get("cross_paper_bridge") and self._specificity_enabled()
                        else ""
                    )
                    off_canvas_label = ""
                    if path.get("off_canvas_bridge") and len(path.get("names") or []) >= 2:
                        off_canvas_label = f"; OFF-CANVAS BRIDGE: {path['names'][1]}"
                    context_lines.append(
                        f"- [GATE TIER {path['gate_tier']}; "
                        f"{usage}{rescue_label}{diversity_label}{bridge_label}{off_canvas_label}] "
                        f"{self._format_path(path['node_ids'])} (Score: {path['score']:.2f})"
                    )
            context_lines[0] = f"[DIRECTIONAL MECHANISTIC EDGES: {dir_flag}]"
            if not any(path["retrieval_safe"] for path in structured_paths):
                context_lines.append("No query-aligned graph paths passed the retrieval gate.")

        # Inject Macro-Level Functional Communities only when not scoped to visible nodes
        if allowed_nodes is None and endpoint_nodes is None:
            macro_community_context = self.get_macro_community_context(
                query=query, relevant_nodes=valid_nodes, top_k=2
            )
            if macro_community_context:
                context_lines.append("")
                context_lines.append(macro_community_context)

        context_text = self._resolve_sentence_groups("\n".join(context_lines))
        return context_text, (structured_paths if candidate_records else [])

    @staticmethod
    def _select_gated_candidate_paths(
        candidate_paths: list[dict],
        strict_limit: int = 20,
        diversity_limit: int = 3,
        mechanism_diversity_limit: int = 2,
        bridge_limit: int = 0,
    ) -> tuple[list[dict], bool, str]:
        """Select strict/rescued paths and add bounded, claim-safe bridge diversity."""
        strict_paths = list(candidate_paths[:strict_limit])
        rescue_triggered = not any(path["claim_safe"] for path in strict_paths)
        rescue_outcome = "not_needed"
        if rescue_triggered:
            claim_safe = [path for path in candidate_paths if path["claim_safe"]]
            retrieval_only = [
                path
                for path in candidate_paths
                if path["retrieval_safe"] and not path["claim_safe"]
            ]
            if claim_safe:
                rescue_outcome = "tier_a_recovered"
                selected = (claim_safe[:10] + retrieval_only)[:strict_limit]
            elif retrieval_only:
                rescue_outcome = "tier_b_retrieval_only"
                selected = retrieval_only[:strict_limit]
            else:
                rescue_outcome = "no_usable_path"
                selected = strict_paths
        else:
            selected = strict_paths

        diversity_ids: set[int] = set()
        if not rescue_triggered and diversity_limit > 0:
            existing_bridges = {
                tuple(map(str, path["node_ids"][1:-1]))
                for path in selected
                if path.get("claim_safe") and len(path.get("node_ids", [])) >= 3
            }
            for candidate in candidate_paths[strict_limit:]:
                node_ids = candidate.get("node_ids", [])
                if not candidate.get("claim_safe") or len(node_ids) < 3:
                    continue
                bridge_id = tuple(map(str, node_ids[1:-1]))
                if bridge_id in existing_bridges:
                    continue
                replacement_index = next(
                    (
                        index
                        for index in range(len(selected) - 1, -1, -1)
                        if selected[index].get("gate_tier") == "C"
                    ),
                    None,
                )
                if replacement_index is None:
                    replacement_index = next(
                        (
                            index
                            for index in range(len(selected) - 1, -1, -1)
                            if selected[index].get("gate_tier") == "B"
                        ),
                        None,
                    )
                if replacement_index is None:
                    # When all strict_limit slots are filled by Tier-A 1-hop edges
                    # (common when queried entities are directly connected hubs),
                    # allow replacing the lowest-ranked non-endpoint-spanning 1-hop
                    # edge so claim-safe 2-hop intermediate bridges are not crowded out.
                    replacement_index = next(
                        (
                            index
                            for index in range(len(selected) - 1, -1, -1)
                            if len(selected[index].get("node_ids", [])) == 2
                            and not selected[index]
                            .get("anchor_features", {})
                            .get("path_spans_multiple_anchor_types")
                        ),
                        None,
                    )
                if replacement_index is None:
                    break
                selected[replacement_index] = candidate
                diversity_ids.add(id(candidate))
                existing_bridges.add(bridge_id)
                if len(diversity_ids) >= diversity_limit:
                    break

        # A query naming a generic category ("microRNA", "SNP") only resolves to
        # specific graph entities (e.g. a particular miR-*) through category
        # expansion (see _extract_query_anchors' mechanism_ids), not by literal
        # name -- so a concrete, single-hop fact about one of them (e.g. "miR-155
        # promotes neuroinflammation") ranks below the many generic hub-to-hub
        # edges that DO match the query literally, and can land just outside
        # strict_limit even after anchor scoring already favors it. Checks
        # retrieval_safe (tiers A and B), not claim_safe alone: a specific
        # miRNA's evidence quote often doesn't verbatim-align with the extracted
        # relation label closely enough for tier A, landing it at tier B
        # ("RETRIEVAL-ONLY") -- exactly the epistemic status Layer 2's
        # association/speculative-inference rules are designed for, and still
        # far more useful there than being invisible entirely. Rescue a small,
        # bounded number of such facts the same way bridge diversity above
        # rescues distinct mechanism bridges, so the concrete entity the user
        # actually asked about isn't silently dropped in favor of generic
        # evidence the model already has several copies of.
        if not rescue_triggered and mechanism_diversity_limit > 0:
            mechanism_hits_seen = {
                node_id
                for path in selected
                if path.get("retrieval_safe")
                for node_id in path.get("node_ids", [])
                if node_id in path.get("anchor_features", {}).get("mechanism_anchor_ids", [])
            }
            mechanism_diversity_count = 0
            for candidate in candidate_paths[strict_limit:]:
                if id(candidate) in diversity_ids or not candidate.get("retrieval_safe"):
                    continue
                node_ids = candidate.get("node_ids", [])
                mechanism_anchor_ids = candidate.get("anchor_features", {}).get(
                    "mechanism_anchor_ids", []
                )
                new_mechanism_hits = {
                    node_id
                    for node_id in node_ids
                    if node_id in mechanism_anchor_ids and node_id not in mechanism_hits_seen
                }
                if not new_mechanism_hits:
                    continue
                replacement_index = next(
                    (
                        index
                        for index in range(len(selected) - 1, -1, -1)
                        if selected[index].get("gate_tier") == "C"
                    ),
                    None,
                )
                if replacement_index is None:
                    replacement_index = next(
                        (
                            index
                            for index in range(len(selected) - 1, -1, -1)
                            if selected[index].get("gate_tier") == "B"
                        ),
                        None,
                    )
                if replacement_index is None:
                    break
                selected[replacement_index] = candidate
                diversity_ids.add(id(candidate))
                mechanism_hits_seen.update(new_mechanism_hits)
                mechanism_diversity_count += 1
                if mechanism_diversity_count >= mechanism_diversity_limit:
                    break

        # Cross-paper bridge quota: a 2-hop chain whose hops come from different papers is
        # what the graph adds beyond reading abstracts one at a time, but min-link scoring
        # ranks it below the many 1-hop facts. Reserve up to bridge_limit slots for
        # retrieval-safe bridges through a specific (non-hub) middle node, displacing tier C,
        # then tier B non-bridges, then 1-hop paths that do not span several query anchors.
        bridge_ids: set[int] = set()

        def is_bridge(path: dict) -> bool:
            return bool(
                path.get("cross_paper_bridge")
                and path.get("retrieval_safe")
                and path.get("middle_node_specific", True)
            )

        if bridge_limit > 0:
            have = sum(is_bridge(path) for path in selected)
            selected_ids = {id(path) for path in selected}
            for candidate in candidate_paths:
                if have >= bridge_limit:
                    break
                if id(candidate) in selected_ids or not is_bridge(candidate):
                    continue
                protected = diversity_ids | bridge_ids
                if len(selected) < strict_limit:
                    replacement_index = len(selected)
                    selected.append(candidate)
                else:
                    replacement_index = next(
                        (
                            index
                            for tier in ("C", "B")
                            for index in range(len(selected) - 1, -1, -1)
                            if selected[index].get("gate_tier") == tier
                            and not is_bridge(selected[index])
                            and id(selected[index]) not in protected
                        ),
                        None,
                    )
                    if replacement_index is None:
                        replacement_index = next(
                            (
                                index
                                for index in range(len(selected) - 1, -1, -1)
                                if len(selected[index].get("node_ids", [])) == 2
                                and not selected[index]
                                .get("anchor_features", {})
                                .get("path_spans_multiple_anchor_types")
                                and id(selected[index]) not in protected
                            ),
                            None,
                        )
                    if replacement_index is None:
                        break
                    selected_ids.discard(id(selected[replacement_index]))
                    selected[replacement_index] = candidate
                selected_ids.add(id(candidate))
                bridge_ids.add(id(candidate))
                have += 1

        if diversity_ids or bridge_ids:
            selected.sort(key=lambda path: int(path.get("candidate_rank", 0) or 0))

        for path in selected:
            path["rescue_triggered"] = rescue_triggered
            path["rescue_added"] = rescue_triggered and path["candidate_rank"] > strict_limit
            path["rescue_outcome"] = rescue_outcome
            path["diversity_added"] = id(path) in diversity_ids
            path["bridge_added"] = id(path) in bridge_ids
        return selected, rescue_triggered, rescue_outcome

    def _build_structured_path_entry(self, path_record: dict, candidate_rank: int) -> dict:
        """Build the auditable path payload shared by strict and rescue candidates."""
        path = path_record["path"]
        is_comm = self.graph.graph.get("num_communities", 0) > 0
        suffix = "_comm" if is_comm else ""
        names = [self.graph.nodes[node_id].get("name", node_id) for node_id in path]
        stable_ids = [generate_stable_id(f"node_{node_id}{suffix}") for node_id in path]
        edge_supports = []
        for index in range(len(path) - 1):
            u, v = path[index], path[index + 1]
            support = (
                self._select_edge_support(
                    self.graph.edges[u, v], self.claim_confidence_threshold
                )
                if self.graph.has_edge(u, v)
                else self._empty_edge_support()
            )
            edge_supports.append(support)

        gate = self._classify_path_gate(path, edge_supports, path_record["anchor_features"])
        if os.getenv("NETMEDEX_DISABLE_PATH_GATE", "").strip().lower() in {"1", "true", "yes"}:
            # Ablation only: keep every candidate path, as before the evidence
            # gate existed (the v1.4 benchmark ran without it).
            gate = {**gate, "gate_tier": "A", "claim_safe": True, "retrieval_safe": True,
                    "gate_reasons": [*gate.get("gate_reasons", []), "gate_disabled"]}
        return {
            "path": stable_ids,
            "node_ids": list(path),
            "names": names,
            "node_aliases": [
                sorted(
                    str(alias)
                    for alias in (self.graph.nodes[node_id].get("aliases", set()) or set())
                    if alias
                )
                for node_id in path
            ],
            "relations": [support["selected_relation"] for support in edge_supports],
            "edge_pmids": [
                [support["selected_pmid"]] if support["selected_pmid"] else []
                for support in edge_supports
            ],
            "edge_is_directional": [support["directional"] for support in edge_supports],
            "edge_evidence_quotes": [
                [support["selected_quote"]] if support["selected_quote"] else []
                for support in edge_supports
            ],
            "edge_evidence_complete": [
                support["support_tier"] == "A" for support in edge_supports
            ],
            "edge_supports": edge_supports,
            # Every paper behind each hop (edge_pmids keeps only the one selected for the
            # quote), so a multi-paper consensus can be told apart from a single finding.
            "edge_pmid_sets": [
                sorted(self._edge_papers(path[i], path[i + 1])) for i in range(len(path) - 1)
            ],
            "edge_support_counts": [
                len(self._edge_papers(path[i], path[i + 1])) for i in range(len(path) - 1)
            ],
            "cross_paper_bridge": self._is_cross_paper_bridge(path),
            "middle_node_specific": len(path) != 3 or not self._is_background_node(path[1]),
            "score": round(path_record["score"], 3),
            "base_score": round(path_record["base_score"], 3),
            "anchor_bonus": round(path_record["anchor_bonus"], 3),
            "anchor_features": path_record["anchor_features"],
            "candidate_rank": candidate_rank,
            "off_canvas_bridge": bool(path_record.get("off_canvas_bridge", False)),
            "off_canvas_bridge_node": path_record.get("off_canvas_bridge_node"),
            **gate,
            "hop_count": len(path) - 1,
        }

    def _is_valid_off_canvas_bridge_node(self, node_id: str) -> bool:
        """Return True iff `node_id` is a specific, low-degree molecular/pathway mediator."""
        if not self.graph.has_node(node_id) or not self._is_valid_node(node_id):
            return False
        node_data = self.graph.nodes.get(node_id, {})
        n_type = str(node_data.get("type", "")).strip().lower()
        if n_type not in self.OFF_CANVAS_BRIDGE_TYPES:
            return False
        name_norm = " ".join(str(node_data.get("name", "") or "").strip().lower().split())
        if len(name_norm) < 2 or name_norm in self.OFF_CANVAS_BRIDGE_ARTIFACT_NAMES:
            return False
        if is_generic_intermediate(node_data, node_id):
            return False
        if self._is_background_node(node_id):
            return False
        if self.graph.degree(node_id) >= self.OFF_CANVAS_BRIDGE_MAX_DEGREE:
            return False
        return True

    def _is_review_or_insilico_only_support(self, edge_data: dict, support: dict) -> bool:
        """Return True when the winning edge support rests purely on a Review or In silico claim."""
        pmid = support.get("selected_pmid")
        if not pmid:
            return False
        pmid_str = str(pmid)
        pmid_meta = (self.graph.graph.get("pmid_metadata") or {}).get(pmid_str) or {}
        if pmid_meta.get("is_review") is True:
            return True
        if str(pmid_meta.get("study_category", "")).strip().lower() == "review":
            return True
        claims_map = edge_data.get("claims") or {}
        claims_for_pmid = claims_map.get(pmid_str) or claims_map.get(pmid) or []
        if isinstance(claims_for_pmid, list) and claims_for_pmid:
            rel_low = str(support.get("selected_relation", "")).casefold()
            matching = [
                c
                for c in claims_for_pmid
                if isinstance(c, dict) and str(c.get("relation", "")).casefold() == rel_low
            ]
            target_claims = matching or [c for c in claims_for_pmid if isinstance(c, dict)]
            if target_claims and all(
                str(c.get("system", "")).strip().lower() == "in silico"
                for c in target_claims
            ):
                return True
        return False

    def _is_valid_node(self, node_id: str) -> bool:
        """Check if node should be included based on Ontology Filtering."""
        node_data = self.graph.nodes.get(node_id, {})
        n_type = str(node_data.get("type", "entity")).lower()

        if n_type == "species" and self._is_viral_pathogen_node(node_id, node_data):
            return True
        if n_type in self.IGNORED_NODE_TYPES:
            return False

        # If we have a strict whitelist, check it
        if self.VALID_NODE_TYPES and n_type not in self.VALID_NODE_TYPES:
            return False

        return True

    @staticmethod
    def _is_viral_pathogen_node(node_id: str, node_data: dict) -> bool:
        """Retain viral pathogen entities without reopening general Species noise."""
        values = {
            str(node_data.get("name", "")),
            *map(str, node_data.get("aliases", set()) or set()),
        }
        for value in values:
            normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())
            if "virus" in normalized.split() or "viral" in normalized.split():
                return True
            compact = normalized.replace(" ", "")
            # Common biomedical virus abbreviations end in V. Requiring an
            # all-alphanumeric 3-6 character token avoids admitting organism
            # names or generic words that merely contain the letter v.
            if 3 <= len(compact) <= 6 and compact.endswith("v") and compact.isalnum():
                return True
        return False

    def score_edge_components(
        self,
        u: str,
        v: str,
        edge_data: dict,
        max_edge_weight: float,
        semantic_relevance_map: dict[str, float],
    ) -> dict[str, float]:
        """Score a single edge and expose the raw sub-components (npmi, calibrated confidence,
        query relevance) alongside the final blended score, instead of only the final float.

        This is the single source of truth for edge scoring -- `_extract_top_k_paths`'s
        `calculate_score` closure calls this and keeps only `final_score`, so there is no
        duplicated scoring logic to drift out of sync. Exposed as a public method (rather than
        staying a private closure) so calibration tooling can call it directly on arbitrary
        (u, v, edge_data) triples without re-deriving max_edge_weight/semantic_relevance_map
        traversal state itself.
        """
        # 1. Topological Evidence (NPMI) - 30%
        npmi = edge_data.get("edge_weight", 0) / max_edge_weight

        # 2. Semantic Extraction Confidence - 40%
        # Calibrate confidence based on relation strength and evidence frequency
        confidence_values = []
        for by_relation in (edge_data.get("confidences", {}) or {}).values():
            if not isinstance(by_relation, dict):
                continue
            for value in by_relation.values():
                try:
                    confidence_values.append(float(value))
                except (TypeError, ValueError):
                    continue
        # Semantic graph edges store confidence as
        # {pmid: {relation_type: score}}, not as a scalar `confidence` attribute.
        # Falling back to 0.5 preserves co-mention/BioREx behavior when no semantic score
        # exists, while semantic edges now use their actual mean extraction confidence.
        raw_conf = (
            sum(confidence_values) / len(confidence_values)
            if confidence_values
            else float(edge_data.get("confidence", 0.5))
        )

        # Relation Strength: Directional/Mechanistic relations are more valuable than generic associations
        rel_types = set()
        pmid_count = 0
        if "relations" in edge_data:
            rels_obj = edge_data["relations"]
            if isinstance(rels_obj, dict):
                pmid_count = len(rels_obj)
                for pmid_rels in rels_obj.values():
                    if isinstance(pmid_rels, (list, set)):
                        rel_types.update(pmid_rels)
                    elif pmid_rels:
                        rel_types.add(pmid_rels)
            elif isinstance(rels_obj, (list, set)):
                pmid_count = len(edge_data.get("pmids", [])) or 1
                rel_types.update(rels_obj)

        strength_mult = 1.0
        if any(is_directional_relation(t) for t in rel_types):
            strength_mult = 1.1  # Mechanistic boost
        elif any(t in ("associated_with", "related_to", "co_occurs_with") for t in rel_types):
            strength_mult = 0.9  # Weak association penalty

        # Evidence Frequency: More papers supporting the edge increases its trustworthiness
        evidence_boost = min(1.2, 1.0 + (max(0, pmid_count - 1) * 0.05))

        calibrated_conf = float(raw_conf) * strength_mult * evidence_boost
        calibrated_conf = min(1.0, calibrated_conf)  # Cap at 1.0

        # 3. Query Relevance (Semantic proximity to user question) - 30%
        u_rel = semantic_relevance_map.get(u, 0.5)
        v_rel = semantic_relevance_map.get(v, 0.5)
        rel_score = max(u_rel, v_rel)

        base_score = (float(npmi) * 0.3) + (float(calibrated_conf) * 0.4) + (float(rel_score) * 0.3)

        # 4. Ontology Weighting (Gene/Disease Boost)
        u_type = str(self.graph.nodes[u].get("type", "")).lower()
        v_type = str(self.graph.nodes[v].get("type", "")).lower()
        ontology_multiplier = max(
            self.TYPE_WEIGHTS.get(u_type, 1.0), self.TYPE_WEIGHTS.get(v_type, 1.0)
        )

        return {
            "npmi": float(npmi),
            "raw_conf": float(raw_conf),
            "strength_mult": strength_mult,
            "evidence_boost": evidence_boost,
            "calibrated_conf": calibrated_conf,
            "rel_score": float(rel_score),
            "base_score": base_score,
            "ontology_multiplier": ontology_multiplier,
            "final_score": base_score * ontology_multiplier,
        }

    @staticmethod
    def _normalize_anchor_text(value: object) -> str:
        """Normalize entity/query text while retaining non-Latin biomedical names."""
        normalized_value = str(value).casefold()
        for source, target in GraphRetriever.MULTILINGUAL_QUERY_ALIASES:
            normalized_value = normalized_value.replace(source, target)
        tokens = re.sub(r"[^\w]+", " ", normalized_value).split()
        normalized_tokens = []
        for token in tokens:
            # Conservative plural folding covers disease(s), mechanism(s), and
            # cell type(s), while protecting common biomedical/grammar endings.
            protected = ("ss", "us", "is", "ous", "ics", "osis")
            if (
                len(token) > 4
                and token.endswith("s")
                and not token.endswith(protected)
                and token not in {"does", "has", "this", "versus"}
            ):
                token = token[:-1]
            normalized_tokens.append(token)
        return " ".join(normalized_tokens)

    @classmethod
    def _endpoint_lexically_compatible(
        cls, phrase: str, node_id: str, node_data: dict
    ) -> bool:
        """Reject semantically nearby nodes that do not denote the endpoint.

        Vector similarity is useful for ontology variants (for example,
        ``mitochondrial dysfunction`` versus ``mitochondrial disease``), but by
        itself can silently substitute a sibling outcome such as pyroptosis for
        apoptosis.  Require a shared informative token, compact exact form, or
        an acronym match before a semantic hit may fill an explicit endpoint.
        """
        normalized_phrase = cls._normalize_anchor_text(phrase)
        phrase_tokens = set(normalized_phrase.split())
        stopwords = {
            "a", "an", "and", "by", "event", "effect", "from", "in", "of",
            "on", "or", "the", "to", "with", "blockade", "deficiency",
        }
        informative_phrase_tokens = {
            token for token in phrase_tokens if len(token) >= 3 and token not in stopwords
        }
        acronym_stopwords = {"a", "an", "and", "by", "from", "in", "of", "on", "or", "the", "to", "with"}
        acronym = "".join(
            token[0]
            for token in normalized_phrase.split()
            if token and token not in acronym_stopwords
        )
        values = {
            str(node_id),
            str(node_data.get("name", "")),
            *map(str, node_data.get("aliases", set()) or set()),
        }
        for value in values:
            normalized_value = cls._normalize_anchor_text(value)
            if not normalized_value:
                continue
            compact_value = normalized_value.replace(" ", "")
            if compact_value == normalized_phrase.replace(" ", ""):
                return True
            value_tokens = set(normalized_value.split())
            if informative_phrase_tokens & value_tokens:
                return True
            if len(acronym) >= 3 and compact_value == acronym:
                return True
        return False

    def _extract_query_anchors(
        self,
        query: str | None,
        semantic_relevance_map: dict[str, float],
        semantic_source_ids: set[str] | None = None,
        semantic_target_ids: set[str] | None = None,
    ) -> dict:
        """Extract deterministic source, target, mechanism, and context anchors."""
        normalized_query = self._normalize_anchor_text(query or "")
        padded_query = f" {normalized_query} "
        compact_query = normalized_query.replace(" ", "")
        exact_matches = []

        for node_id, node_data in self.graph.nodes(data=True):
            aliases = {str(node_id), str(node_data.get("name", ""))}
            raw_aliases = node_data.get("aliases", set()) or set()
            if isinstance(raw_aliases, str):
                raw_aliases = {raw_aliases}
            aliases.update(str(alias) for alias in raw_aliases if alias)
            positions = []
            for alias in aliases:
                normalized_alias = self._normalize_anchor_text(alias)
                if not normalized_alias:
                    continue
                position = padded_query.find(f" {normalized_alias} ")
                compact_alias = normalized_alias.replace(" ", "")
                # Gene symbols frequently differ only by punctuation or an
                # isoform suffix (IL-17 vs IL17A). Restrict compact-prefix
                # matching to aliases containing digits to avoid broad words.
                if position < 0 and any(char.isdigit() for char in compact_alias):
                    compact_stem = compact_alias
                    if compact_stem[-1:].isalpha() and compact_stem[-2:-1].isdigit():
                        compact_stem = compact_stem[:-1]
                    for candidate in (compact_alias, compact_stem):
                        if len(candidate) >= 4 and candidate in compact_query:
                            position = compact_query.find(candidate)
                            break
                if position >= 0:
                    positions.append((position, -len(normalized_alias)))
            if positions:
                position, negative_length = min(positions)
                exact_matches.append((position, negative_length, node_id))

        exact_matches.sort(key=lambda item: (item[0], item[1], str(item[2])))
        # Prefer a complete biomedical phrase over a different node matching
        # only a nested generic fragment (for example, "hepatocellular
        # carcinoma" over "carcinoma", or "chronic HBV infection" over
        # "infection"). Identical spans remain grouped as aliases.
        longest_span_matches = []
        for position, negative_length, node_id in exact_matches:
            length = -negative_length
            end = position + length
            nested_in_longer = any(
                other_position <= position
                and other_position + (-other_negative_length) >= end
                and (-other_negative_length) > length
                for other_position, other_negative_length, _ in exact_matches
            )
            if not nested_in_longer:
                longest_span_matches.append((position, negative_length, node_id))
        exact_matches = longest_span_matches

        # Multiple graph nodes can represent the same biomedical entity (for
        # example, species-specific CFTR IDs or duplicate ontology IDs).  Keep
        # every node that matched the same query span in one endpoint group so
        # a path is not rejected merely because it uses a different canonical
        # ID than the first one encountered.
        exact_match_groups = []
        for position, negative_length, node_id in exact_matches:
            group_key = (position, negative_length)
            if not exact_match_groups or exact_match_groups[-1][0] != group_key:
                exact_match_groups.append((group_key, []))
            exact_match_groups[-1][1].append(node_id)

        exact_ids = []
        for _, _, node_id in exact_matches:
            if node_id not in exact_ids:
                exact_ids.append(node_id)

        mechanism_cues = (
            "how",
            "why",
            "mechanism",
            "pathway",
            "mediate",
            "mediated",
            "via",
            "through",
            "effect of",
            "如何",
            "為何",
            "机制",
            "機制",
            "透過",
            "經由",
            "路徑",
            "中介",
        )
        mechanism_requested = any(cue in normalized_query for cue in mechanism_cues)
        negative_mechanism_requested = any(
            cue in normalized_query
            for cue in (
                "inhibit",
                "suppress",
                "reduce",
                "decrease",
                "block",
                "prevent",
                "protect",
                "抑制",
                "降低",
                "阻斷",
                "保護",
            )
        )

        # An entity explicitly introduced by "via/through/透過/經由" is a bridge
        # candidate and should not be mistaken for the question's target endpoint.
        mechanism_ids = set()
        contextual_ids = set()
        for position, negative_length, node_id in exact_matches:
            prefix = padded_query[:position].rstrip()
            match_end = position + (-negative_length) + 2
            suffix = padded_query[match_end:].lstrip()
            if re.search(r"(?:via|through|mediated by|透過|經由)\s*$", prefix) or re.match(
                r"^(?:mediated|中介)", suffix
            ):
                mechanism_ids.add(node_id)

            # A trailing population/model phrase such as "in cancer cells" or
            # "among patients" constrains the question but is not the target
            # of the requested source-to-target relation.
            if re.search(r"(?:\bin|\bwithin|\bamong)\s*$", prefix):
                contextual_ids.add(node_id)

        # Generic miRNA/lncRNA wording denotes a mechanism family rather than
        # one literal node name. Expand it deterministically to matching nodes --
        # but only for a genuinely generic mention, never for "miRNA-155", which
        # names one entity (see mentions_category_generically).
        from netmedex.utils import (
            LNCRNA_QUERY_TRIGGERS,
            MIRNA_QUERY_TRIGGERS,
            is_lncrna_node,
            is_mirna_node,
            mentions_category_generically,
        )

        if mentions_category_generically(query, MIRNA_QUERY_TRIGGERS):
            for node_id, node_data in self.graph.nodes(data=True):
                if is_mirna_node(
                    node_data.get("name"),
                    aliases=node_data.get("aliases"),
                    node_type=node_data.get("type"),
                ):
                    mechanism_ids.add(node_id)
        if mentions_category_generically(query, LNCRNA_QUERY_TRIGGERS):
            for node_id, node_data in self.graph.nodes(data=True):
                if is_lncrna_node(
                    node_data.get("name"),
                    aliases=node_data.get("aliases"),
                    node_type=node_data.get("type"),
                ):
                    mechanism_ids.add(node_id)

        endpoint_groups = []
        for _, group_ids in exact_match_groups:
            endpoint_group = [
                node_id
                for node_id in group_ids
                if node_id not in mechanism_ids and node_id not in contextual_ids
            ]
            if endpoint_group:
                endpoint_groups.append(endpoint_group)

        source_ids = set()
        target_ids = set()
        if len(endpoint_groups) >= 2:
            if " between " in padded_query or "之間" in normalized_query:
                for endpoint_group in endpoint_groups:
                    source_ids.update(endpoint_group)
                    target_ids.update(endpoint_group)
            else:
                source_ids.update(endpoint_groups[0])
                target_ids.update(endpoint_groups[-1])
        elif endpoint_groups:
            source_ids.update(endpoint_groups[0])

        endpoint_phrases = self._extract_endpoint_phrases(query)
        if endpoint_phrases:
            source_phrase, target_phrase = endpoint_phrases

            def phrase_matches(phrase: str) -> set[str]:
                normalized_phrase = self._normalize_anchor_text(phrase)
                padded_phrase = f" {normalized_phrase} "
                phrase_tokens = set(normalized_phrase.split())
                exact_matches: list[tuple[int, int, str, bool]] = []  # start, end, id, specific
                token_matches: list[tuple[int, str]] = []

                def is_specific(value: str, normalized: str) -> bool:
                    """A named entity rather than a generic word: mixed case or a
                    digit as written in the question (mTOR, AMPK, IL-6), or
                    several words (hepatitis B). "signaling", "cancer" and
                    "infection" are not."""
                    if len(normalized.split()) >= 2 or any(ch.isdigit() for ch in normalized):
                        return True
                    # The endpoint phrase is already lower-cased; look at the question.
                    found = re.search(rf"(?<!\w){re.escape(value)}(?!\w)", query or "", re.IGNORECASE)
                    surface = found.group(0) if found else ""
                    return any(ch.isupper() for ch in surface)

                for candidate_id, candidate_data in self.graph.nodes(data=True):
                    if candidate_id in mechanism_ids or candidate_id in contextual_ids:
                        continue  # bridges and "in cancer cells" are never endpoints
                    values = {
                        str(candidate_data.get("name", "")),
                        *map(str, candidate_data.get("aliases", set()) or set()),
                    }
                    for value in values:
                        normalized = self._normalize_anchor_text(value)
                        if not normalized:
                            continue
                        start = padded_phrase.find(f" {normalized} ")
                        if start >= 0:
                            exact_matches.append((start, start + len(normalized), candidate_id,
                                                  is_specific(value, normalized)))
                        candidate_tokens = set(normalized.split())
                        sufficiently_specific = len(candidate_tokens) >= 2 or (
                            len(candidate_tokens) == 1
                            and len(next(iter(candidate_tokens))) >= 5
                        )
                        if sufficiently_specific and candidate_tokens <= phrase_tokens:
                            token_matches.append((len(candidate_tokens), candidate_id))

                # Prefer named entities over generic words. Keeping only the
                # single longest match (the previous rule) dropped separate named
                # entities: in "AMPK-mediated inhibition of mTOR signaling in
                # cancer cells" the 9-letter "signaling" beat "mTOR", so
                # metformin -> mTOR paths failed endpoint alignment and were
                # discarded. A match covered by a longer one ("carcinoma" inside
                # "hepatocellular carcinoma") is still dropped.
                uncovered = [
                    (start, end, candidate_id, specific)
                    for start, end, candidate_id, specific in exact_matches
                    if not any(
                        o_start <= start and end <= o_end and (o_end - o_start) > (end - start)
                        for o_start, o_end, _other, _spec in exact_matches
                    )
                ]
                most_tokens = max((count for count, _c in token_matches), default=0)
                top_token_ids = {c for count, c in token_matches if count == most_tokens}
                specific_ids = {c for _s, _e, c, spec in uncovered if spec}
                if most_tokens >= 2:
                    specific_ids |= top_token_ids
                if specific_ids:
                    return specific_ids
                # Only generic words: keep the longest, as before ("apoptosis").
                selected = set(top_token_ids)
                if exact_matches:
                    longest = max(end - start for start, end, _c, _s in exact_matches)
                    selected.update(c for start, end, c, _s in exact_matches if end - start == longest)
                return selected

            phrase_source_ids = phrase_matches(source_phrase) - mechanism_ids
            phrase_target_ids = phrase_matches(target_phrase) - mechanism_ids
            # Once an explicit bridge grammar is recognized, positional
            # matches from the whole question must not leak between roles. A
            # generic word inside the source phrase (for example "infection"
            # in "chronic HBV infection") is not a target merely because the
            # true target uses a different ontology word order.
            source_ids = phrase_source_ids
            target_ids = phrase_target_ids

        if not target_ids and source_ids and mechanism_ids:
            target_ids.update(mechanism_ids)
        if not source_ids and semantic_source_ids:
            source_ids.update(
                node_id for node_id in semantic_source_ids if node_id in self.graph
            )
        if not target_ids and semantic_target_ids:
            target_ids.update(
                node_id
                for node_id in semantic_target_ids
                if node_id in self.graph and node_id not in source_ids
            )

        semantic_ids = {
            node_id
            for node_id, score in semantic_relevance_map.items()
            if node_id in self.graph and float(score) >= 0.6
        }
        return {
            "source_ids": source_ids,
            "target_ids": target_ids,
            "mechanism_ids": mechanism_ids,
            "context_ids": set(exact_ids) | semantic_ids | mechanism_ids | contextual_ids,
            "contextual_ids": contextual_ids,
            "semantic_ids": semantic_ids,
            "mechanism_requested": mechanism_requested,
            "negative_mechanism_requested": negative_mechanism_requested,
            "explicit_endpoint_query": endpoint_phrases is not None,
            "unresolved_source_endpoint": bool(endpoint_phrases and not source_ids),
            "unresolved_target_endpoint": bool(endpoint_phrases and not target_ids),
            "semantic_endpoint_fallback": bool(
                semantic_source_ids or semantic_target_ids
            ),
        }

    @classmethod
    def _extract_endpoint_phrases(cls, query: str | None) -> tuple[str, str] | None:
        """Extract explicit source/target phrases from common bridge questions."""
        normalized = cls._normalize_anchor_text(query or "")
        patterns = (
            r"\bconnect(?:s|ed|ing)?\s+(.+?)\s+to\s+(.+)$",
            r"\blink(?:s|ed|ing)?\s+(.+?)\s+to\s+(.+)$",
            r"\bbetween\s+(.+?)\s+and\s+(.+)$",
        )
        for pattern in patterns:
            match = re.search(pattern, normalized)
            if match:
                return match.group(1).strip(), match.group(2).strip()
        match = re.search(r"連結\s*(.+?)\s*(?:與|和|到)\s*(.+)$", normalized)
        if match:
            return match.group(1).strip(), match.group(2).strip()
        return None

    def _score_path_anchors(self, path: list[str], anchors: dict) -> tuple[float, dict]:
        """Return a bounded query-anchor bonus and auditable path features."""
        start_matches = bool(path and path[0] in anchors["source_ids"])
        end_matches = bool(path and path[-1] in anchors["target_ids"])

        # A query naming 3+ entities (e.g. "how does A regulate C via B") often
        # has a middle entity that never becomes the strict source/target above
        # -- either because it's a category-expanded generic mention ("a
        # specific miRNA" for a query that only says "microRNA"), or because it
        # simply isn't the first/last exact match in a 3+-entity question (e.g.
        # "neuroinflammation" sitting between "resveratrol" and "Alzheimer's
        # disease"). Without this, such an entity's edges get neither the
        # anchor-bonus score boost nor endpoint-alignment credit anywhere in the
        # pipeline, so they're systematically outranked by generic hub-to-hub
        # edges before ever reaching the gate below -- even when, as with a
        # specific miRNA, they're exactly what the question is asking about.
        # Excludes whatever's already counted as the known source/target (a
        # trivial match there -- e.g. every path's own start node -- would
        # defeat the discrimination this bonus exists to provide), and never
        # applies to an explicit "connect A to B" bridge query, where an
        # unresolved named endpoint must stay a hard miss.
        if not anchors.get("explicit_endpoint_query"):
            novel_context_ids = anchors["context_ids"] - anchors["source_ids"] - anchors["target_ids"]
            if novel_context_ids:
                start_matches = start_matches or bool(path and path[0] in novel_context_ids)
                end_matches = end_matches or bool(path and path[-1] in novel_context_ids)

        bridge_matches = False
        if len(path) >= 3:
            bridges = path[1:-1]
            bridge_matches = any(
                bridge in anchors["mechanism_ids"] or bridge in anchors["semantic_ids"]
                for bridge in bridges
            )
            if not bridge_matches and (
                anchors["mechanism_requested"] or (start_matches and end_matches and len(path) == 3)
            ):
                supports = [
                    self._select_edge_support(
                        self.graph.edges[path[i], path[i + 1]],
                        self.claim_confidence_threshold,
                    )
                    for i in range(len(path) - 1)
                ]
                if anchors["mechanism_requested"]:
                    bridge_matches = any(support["directional"] for support in supports)
                else:
                    # Closed 2-hop triad (A -> B -> C) where both A and C are query-matched
                    # endpoints (even if A and C also share a direct 1-hop edge): recognize B
                    # as a plausible intermediate mechanism when both legs have complete Tier-A
                    # evidence, at least one leg is directional, and B is not a Species node.
                    mid_node = self.graph.nodes.get(bridges[0], {})
                    bridge_matches = (
                        str(mid_node.get("type", "")).lower() != "species"
                        and all(support["support_tier"] == "A" for support in supports)
                        and any(support["directional"] for support in supports)
                    )

        spans_multiple = (start_matches and end_matches) or (
            bridge_matches and (start_matches or end_matches)
        )

        # A lone source match is common to every path traversed from that source,
        # so it is exposed as a feature but does not inflate absolute edge scores.
        bonus = 0.0
        if end_matches:
            bonus += 0.04
        if bridge_matches:
            bonus += 0.04
        if spans_multiple:
            bonus += 0.04
        bonus = min(0.12, bonus)

        features = {
            "source_anchor_ids": sorted(str(node_id) for node_id in anchors["source_ids"]),
            "target_anchor_ids": sorted(str(node_id) for node_id in anchors["target_ids"]),
            "mechanism_anchor_ids": sorted(
                str(node_id) for node_id in anchors["mechanism_ids"]
            ),
            "context_anchor_ids": sorted(str(node_id) for node_id in anchors["context_ids"]),
            "mechanism_requested": anchors["mechanism_requested"],
            "negative_mechanism_requested": anchors.get(
                "negative_mechanism_requested", False
            ),
            "explicit_endpoint_query": anchors.get("explicit_endpoint_query", False),
            "unresolved_source_endpoint": anchors.get(
                "unresolved_source_endpoint", False
            ),
            "unresolved_target_endpoint": anchors.get(
                "unresolved_target_endpoint", False
            ),
            "start_matches_query_focus": start_matches,
            "end_matches_query_focus": end_matches,
            "bridge_matches_mechanism_context": bridge_matches,
            "path_spans_multiple_anchor_types": spans_multiple,
        }
        return bonus, features

    def _classify_path_gate(
        self, path: list[str], edge_supports: list[dict], anchor_features: dict
    ) -> dict:
        """Classify a path as claim-safe (A), retrieval-only (B), or discard (C)."""
        reasons = []
        if not edge_supports or any(support["support_tier"] == "C" for support in edge_supports):
            return {
                "gate_tier": "C",
                "gate_reasons": ["missing_relation_support"],
                "claim_safe": False,
                "retrieval_safe": False,
            }

        # A single direct edge (len(path) == 2) traversed "backwards" relative to
        # its recorded source/target is still a perfectly valid, correctly-citable
        # fact -- _format_path now renders it in its true direction regardless of
        # traversal order, so there is nothing wrong to discard. Chaining through
        # 3+ nodes is different: composing "A causes B causes C" into one claim
        # only makes sense if each hop's direction actually flows the way the
        # chain is presented, so a reversed hop there still invalidates the chain.
        multi_hop_direction_contradicted = False
        for index, support in enumerate(edge_supports):
            if not support["directional"]:
                continue
            source = edge_source_node(
                self.graph,
                path[index],
                path[index + 1],
                source_id=self._support_source_id(
                    self.graph.edges[path[index], path[index + 1]], support
                ),
            )
            if source is not None and str(source) != str(path[index]):
                reasons.append(f"direction_contradicted_hop_{index + 1}")
                if len(path) > 2:
                    multi_hop_direction_contradicted = True

        source_anchors = anchor_features.get("source_anchor_ids", [])
        target_anchors = anchor_features.get("target_anchor_ids", [])
        context_anchors = set(anchor_features.get("context_anchor_ids", []))
        start_matches = bool(anchor_features.get("start_matches_query_focus"))
        end_matches = bool(anchor_features.get("end_matches_query_focus"))
        if anchor_features.get("explicit_endpoint_query"):
            endpoint_aligned = bool(source_anchors and target_anchors) and (
                start_matches and end_matches
            )
            if anchor_features.get("unresolved_source_endpoint"):
                reasons.append("unresolved_source_endpoint")
            if anchor_features.get("unresolved_target_endpoint"):
                reasons.append("unresolved_target_endpoint")
        elif target_anchors:
            endpoint_aligned = start_matches and end_matches
        elif source_anchors:
            endpoint_aligned = start_matches
        else:
            # Open-ended / displayed-graph questions with no named entity anchors
            # (e.g., "discuss this graph", "what supports the core conclusions"):
            # allow complete 1-hop / 2-hop literature-backed paths to pass alignment
            # instead of blanket-downgrading the entire graph to RETRIEVAL-ONLY.
            if not context_anchors and len(path) <= 3 and all(
                support["support_tier"] == "A" for support in edge_supports
            ):
                endpoint_aligned = True
                reasons.append("open_query_complete_evidence")
            else:
                endpoint_aligned = False
                if not context_anchors:
                    reasons.append("query_alignment_unknown")

        # A query naming 3+ entities (e.g. "how does A regulate C via B") often
        # has a middle entity -- here, a specific miRNA matched only through
        # generic-term category expansion ("microRNA") rather than by literal
        # name -- that never becomes the strict source/target under the
        # two-entity role split above, even though it's exactly what the
        # question is about. This branch used to be reachable only when the
        # query had NO source/target anchor at all (nearly never, for a real
        # question), silently discarding such paths as tier "C" instead of the
        # "retrieval-only" tier B they deserve. Rescue via a *novel* context
        # anchor -- one that isn't already the known source/target -- whenever
        # the stricter check above failed. Excluding the already-known
        # source/target anchors matters: without it, every path sharing the
        # query's literal start node (i.e. nearly all of them) would trivially
        # "match" via that already-accounted-for anchor, silently defeating the
        # discrimination endpoint_aligned exists to provide. Never applied to an
        # explicit "connect A to B" bridge query, where an unresolved named
        # endpoint must stay a hard discard rather than being papered over.
        if not endpoint_aligned and not anchor_features.get("explicit_endpoint_query"):
            novel_context_anchors = (
                context_anchors - set(map(str, source_anchors)) - set(map(str, target_anchors))
            )
            if novel_context_anchors:
                endpoint_aligned = any(
                    str(node_id) in novel_context_anchors for node_id in path
                )

        reasons.append(
            "query_endpoint_alignment" if endpoint_aligned else "poor_endpoint_alignment"
        )
        every_hop_complete = all(support["support_tier"] == "A" for support in edge_supports)
        if every_hop_complete:
            reasons.append("complete_hop_evidence")
        else:
            for index, support in enumerate(edge_supports):
                if support["support_tier"] != "A":
                    reasons.append(f"incomplete_evidence_hop_{index + 1}")

        bridge_plausible = len(path) < 3 or bool(
            anchor_features.get("bridge_matches_mechanism_context")
        )
        non_composable_hops = [
            (index + 1, self.NON_COMPOSABLE_MULTI_HOP_RELATIONS[relation])
            for index, support in enumerate(edge_supports)
            if (relation := str(support.get("selected_relation", "")).casefold())
            in self.NON_COMPOSABLE_MULTI_HOP_RELATIONS
            and not self._same_paper_composable(path, index, relation)
        ]
        if len(path) >= 3 and non_composable_hops:
            bridge_plausible = False
            reasons.extend(
                f"non_composable_{kind}_hop_{index}"
                for index, kind in non_composable_hops
            )
        if len(path) > 3:
            directional_hops = sum(bool(support["directional"]) for support in edge_supports)
            negative_hops = sum(
                str(support.get("selected_relation", "")).casefold()
                in self.NEGATIVE_RELATIONS
                for support in edge_supports
            )
            evidence_pmids = {
                str(support["selected_pmid"])
                for support in edge_supports
                if support.get("selected_pmid")
            }
            bridge_plausible = not non_composable_hops and bool(
                anchor_features.get("explicit_endpoint_query")
                and anchor_features.get("mechanism_requested")
                and directional_hops >= 2
                and len(evidence_pmids) >= 2
                and len(path) <= 5
                and (
                    negative_hops % 2 == 0
                    or anchor_features.get("negative_mechanism_requested")
                )
            )
            if negative_hops % 2 and not anchor_features.get(
                "negative_mechanism_requested"
            ):
                reasons.append("unresolved_path_polarity")
            reasons.append(
                "bounded_mechanistic_multi_hop"
                if bridge_plausible
                else "weak_long_path_mechanism"
            )
        elif len(path) == 3:
            reasons.append("plausible_bridge" if bridge_plausible else "weak_bridge_alignment")

        if multi_hop_direction_contradicted:
            tier = "C"
        elif every_hop_complete and endpoint_aligned and bridge_plausible:
            tier = "A"
        elif endpoint_aligned or not (source_anchors or target_anchors or context_anchors):
            tier = "B"
        else:
            tier = "C"

        return {
            "gate_tier": tier,
            "gate_reasons": reasons,
            "claim_safe": tier == "A",
            "retrieval_safe": tier in {"A", "B"},
        }

    def _extract_top_k_paths(
        self,
        start_nodes: list[str],
        query: str | None,
        max_hops: int,
        top_k: int,
        include_anchor_details: bool = False,
        allowed_nodes: set[str] | None = None,
        endpoint_nodes: set[str] | None = None,
    ) -> list:
        """Traverse, evidence-score, anchor-rerank, and return the top graph paths.

        The default return shape remains ``[(path, score)]`` for compatibility.
        Internal callers can request records containing base score and anchor
        diagnostics for structured evaluation output.
        """
        all_paths = []

        # Pre-compute maximum edge weight for normalization across the requested subnetwork
        max_edge_weight = 1e-6
        for _, _, data in self.graph.edges(data=True):
            w = data.get("edge_weight", 0)
            if w > max_edge_weight:
                max_edge_weight = w

        # Strategy 2.0: Fetch node semantic relevance to the actual user query
        semantic_relevance_map = {}
        semantic_source_ids: set[str] = set()
        semantic_target_ids: set[str] = set()
        if query and self.node_rag:
            logger.info(f"Scoring 2-hop graph relevance for query: {query}")
            # Search for more nodes to ensure we cover the 2-hop neighborhood
            hits = self.node_rag.search_nodes(query, top_k=100)
            semantic_relevance_map = {node_id: score for node_id, score, _ in hits}

            endpoint_phrases = self._extract_endpoint_phrases(query)
            if endpoint_phrases:
                source_phrase, target_phrase = endpoint_phrases

                def best_endpoint_ids(phrase: str) -> set[str]:
                    endpoint_hits = self.node_rag.search_nodes(phrase, top_k=5)
                    endpoint_hits = [
                        hit
                        for hit in endpoint_hits
                        if hit[0] in self.graph
                        and self._endpoint_lexically_compatible(
                            phrase, hit[0], self.graph.nodes[hit[0]]
                        )
                    ]
                    if not endpoint_hits or float(endpoint_hits[0][1]) < 0.5:
                        return set()
                    best_score = float(endpoint_hits[0][1])
                    return {
                        node_id
                        for node_id, score, _meta in endpoint_hits
                        if float(score) >= best_score - 0.03
                    }

                semantic_source_ids = best_endpoint_ids(source_phrase)
                semantic_target_ids = best_endpoint_ids(target_phrase)

        anchors = self._extract_query_anchors(
            query,
            semantic_relevance_map,
            semantic_source_ids=semantic_source_ids,
            semantic_target_ids=semantic_target_ids,
        )

        specificity = self._specificity_enabled()
        requested_relations = self._requested_relation_types(query) if specificity else set()

        def calculate_score(u, v, edge_data):
            score = self.score_edge_components(
                u, v, edge_data, max_edge_weight, semantic_relevance_map
            )["final_score"]
            return score * self._edge_evidence_factor(edge_data) if specificity else score

        def intent_bonus(path: list[str]) -> float:
            if not requested_relations:
                return 0.0
            for i in range(len(path) - 1):
                if self._edge_relation_types(self.graph[path[i]][path[i + 1]]) & requested_relations:
                    return self.RELATION_INTENT_BONUS
            return 0.0

        def annotate(record: dict) -> dict:
            if specificity:
                path = record["path"]
                record["anchor_features"]["relation_intent_match"] = bool(intent_bonus(path))
                record["anchor_features"]["cross_paper_bridge"] = self._is_cross_paper_bridge(path)
            return record

        # Background entities (in >= 25% of the articles, e.g. the pool's own disease) stay
        # query anchors, but traversing from them floods the candidates with generic hub
        # edges. Start from the specific entities whenever the query names any.
        if specificity and len(start_nodes) > 1:
            specific = [n for n in start_nodes if not self._is_background_node(n)]
            if specific and len(specific) < len(start_nodes):
                start_nodes = specific

        # Cap start nodes to prevent O(n²) traversal on large graphs
        MAX_START_NODES = 50
        if len(start_nodes) > MAX_START_NODES:
            # Sort start nodes by query relevance so the most query-relevant nodes are prioritized as start nodes
            if query:
                query_lower = query.lower()

                def get_start_node_priority(node_id):
                    node_data = self.graph.nodes.get(node_id, {})
                    name = str(node_data.get("name", "")).lower().strip()

                    # 1. Substring match of node name/label in query
                    in_query = 0.0
                    if name and name in query_lower:
                        in_query = 2.0
                    elif name:
                        words = [w for w in name.split() if len(w) > 2]
                        if words and any(w in query_lower for w in words):
                            in_query = 1.0

                    # 2. Semantic relevance score
                    sem_score = semantic_relevance_map.get(node_id, 0.0)

                    # 3. Graph degree (as a tie breaker)
                    deg = self.graph.degree(node_id) if self.graph.has_node(node_id) else 0
                    deg_score = min(0.1, deg / 1000.0)

                    return in_query + sem_score + deg_score

                start_nodes = sorted(start_nodes, key=get_start_node_priority, reverse=True)
            else:
                # If no query, sort by degree descending
                start_nodes = sorted(
                    start_nodes,
                    key=lambda n: self.graph.degree(n) if self.graph.has_node(n) else 0,
                    reverse=True,
                )

            # Keep only the top MAX_START_NODES that have edges
            start_nodes = [n for n in start_nodes if self.graph.degree(n) > 0][:MAX_START_NODES]

        visited_paths = set()
        off_canvas_records = []
        visited_off_canvas = set()
        if allowed_nodes is not None:
            endpoint_nodes = None

        for start_node in start_nodes:
            # 1-hop — sorted() ensures deterministic traversal order
            for neighbor in sorted(self.graph.neighbors(start_node)):
                if neighbor == start_node:
                    continue
                if allowed_nodes is not None and neighbor not in allowed_nodes:
                    continue
                if not self._is_valid_node(neighbor):
                    continue

                edge_1 = self.graph[start_node][neighbor]
                score_1 = calculate_score(start_node, neighbor, edge_1)

                if endpoint_nodes is not None and neighbor not in endpoint_nodes:
                    if max_hops >= 2 and self._is_valid_off_canvas_bridge_node(neighbor):
                        end_neighbors = sorted(
                            n2
                            for n2 in self.graph.neighbors(neighbor)
                            if n2 in endpoint_nodes
                            and n2 != start_node
                            and n2 != neighbor
                            and self._is_valid_node(n2)
                        )
                        for n2 in end_neighbors:
                            edge_2 = self.graph[neighbor][n2]
                            score_2 = calculate_score(neighbor, n2, edge_2)
                            path_score = min(score_1, score_2) * 0.8
                            if specificity:
                                path_score *= self._middle_specificity(neighbor)
                            path_sig_2 = (start_node, neighbor, n2)
                            if path_sig_2 not in visited_off_canvas:
                                path_2 = list(path_sig_2)
                                anchor_bonus, anchor_features = self._score_path_anchors(
                                    path_2, anchors
                                )
                                off_canvas_records.append(
                                    annotate({
                                        "path": path_2,
                                        "score": path_score + anchor_bonus + intent_bonus(path_2),
                                        "base_score": path_score,
                                        "anchor_bonus": anchor_bonus,
                                        "anchor_features": anchor_features,
                                        "off_canvas_bridge": True,
                                        "off_canvas_bridge_node": neighbor,
                                    })
                                )
                                visited_off_canvas.add(path_sig_2)
                    continue

                # Use a DIRECTED signature so (A→B) and (B→A) are kept separately.
                # An undirected edge storing "inhibits" may mean A inhibits B when
                # explored from A, and B inhibits A when explored from B; keeping
                # both lets the LLM see the biologically correct direction.
                path_sig_1 = (start_node, neighbor)
                if path_sig_1 not in visited_paths:
                    path_1 = [start_node, neighbor]
                    anchor_bonus, anchor_features = self._score_path_anchors(path_1, anchors)
                    all_paths.append(
                        annotate({
                            "path": path_1,
                            "score": score_1 + anchor_bonus + intent_bonus(path_1),
                            "base_score": score_1,
                            "anchor_bonus": anchor_bonus,
                            "anchor_features": anchor_features,
                        })
                    )
                    visited_paths.add(path_sig_1)

                if max_hops >= 2:
                    # 2-hop — sorted() ensures deterministic traversal order
                    for n2 in sorted(self.graph.neighbors(neighbor)):
                        if n2 == start_node or n2 == neighbor:
                            continue
                        if allowed_nodes is not None and n2 not in allowed_nodes:
                            continue
                        if endpoint_nodes is not None and n2 not in endpoint_nodes:
                            continue
                        if not self._is_valid_node(n2):
                            continue

                        edge_2 = self.graph[neighbor][n2]
                        score_2 = calculate_score(neighbor, n2, edge_2)

                        # Strategy: Reduce False Inferences
                        # Use 'Bottleneck Scoring' (Min-Link) instead of Average.
                        # Also apply a 0.8x penalty for the 2-hop jump to acknowledge increased uncertainty.
                        path_score = min(score_1, score_2) * 0.8
                        if specificity:
                            # A hub middle ("patients", the pool's own disease) links
                            # almost anything and explains little.
                            path_score *= self._middle_specificity(neighbor)

                        # Use a directed-aware sig for 2-hop to distinguish start->mid->end
                        path_sig_2 = (start_node, neighbor, n2)
                        if path_sig_2 not in visited_paths:
                            path_2 = list(path_sig_2)
                            anchor_bonus, anchor_features = self._score_path_anchors(
                                path_2, anchors
                            )
                            all_paths.append(
                                annotate({
                                    "path": path_2,
                                    "score": path_score + anchor_bonus + intent_bonus(path_2),
                                    "base_score": path_score,
                                    "anchor_bonus": anchor_bonus,
                                    "anchor_features": anchor_features,
                                })
                            )
                            visited_paths.add(path_sig_2)

        # For explicit endpoint mechanism questions, search only between the
        # resolved endpoints when a bounded path longer than two hops is
        # requested. This avoids expanding every node neighborhood while still
        # recovering cross-document mechanisms that intrinsically need three
        # or four edges.
        endpoint_paths = []
        if max_hops > 2 and anchors.get("explicit_endpoint_query"):
            for source_id in sorted(anchors["source_ids"], key=str):
                if endpoint_nodes is not None and source_id not in endpoint_nodes:
                    continue
                for target_id in sorted(anchors["target_ids"], key=str):
                    if source_id == target_id:
                        continue
                    if endpoint_nodes is not None and target_id not in endpoint_nodes:
                        continue
                    try:
                        candidates = nx.all_simple_paths(
                            self.graph, source_id, target_id, cutoff=min(max_hops, 4)
                        )
                        for path in islice(candidates, 5000):
                            if len(path) <= 3 or tuple(path) in visited_paths:
                                continue
                            if any(
                                (allowed_nodes is not None and node_id not in allowed_nodes)
                                or (endpoint_nodes is not None and node_id not in endpoint_nodes)
                                or not self._is_valid_node(node_id)
                                for node_id in path[1:-1]
                            ):
                                continue
                            edge_scores = [
                                calculate_score(path[i], path[i + 1], self.graph[path[i]][path[i + 1]])
                                for i in range(len(path) - 1)
                            ]
                            hop_count = len(path) - 1
                            base_score = min(edge_scores) * (0.8 ** (hop_count - 1))
                            anchor_bonus, anchor_features = self._score_path_anchors(path, anchors)
                            endpoint_paths.append(
                                {
                                    "path": list(path),
                                    "score": base_score + anchor_bonus,
                                    "base_score": base_score,
                                    "anchor_bonus": anchor_bonus,
                                    "anchor_features": anchor_features,
                                }
                            )
                            visited_paths.add(tuple(path))
                    except (nx.NetworkXNoPath, nx.NodeNotFound):
                        continue
            all_paths.extend(endpoint_paths)

        # Sort paths by score descending; use path tuple as tie-breaker for determinism
        all_paths.sort(key=lambda item: (-item["score"], tuple(item["path"])))
        selected_paths = all_paths[:top_k]
        if specificity and top_k > 0:
            # Cross-paper bridges through a specific middle score low under min-link x 0.8,
            # so most fall past top_k before the gate can see them. Keep a bounded tail so
            # the bridge quota in _select_gated_candidate_paths has candidates to choose from.
            selected_signatures = {tuple(item["path"]) for item in selected_paths}
            bridge_tail = [
                item for item in all_paths[top_k:]
                if item.get("anchor_features", {}).get("cross_paper_bridge")
                and not self._is_background_node(item["path"][1])
                and tuple(item["path"]) not in selected_signatures
            ][: self.BRIDGE_TAIL]
            selected_paths = selected_paths + bridge_tail
        if max_hops > 2 and endpoint_paths:
            # Global edge scoring favors short, frequent relations. Preserve a
            # very small tail of fully evidenced endpoint-to-endpoint paths so
            # they reach the strict gate instead of being truncated before
            # evidence and direction can be assessed.
            selected_signatures = {tuple(item["path"]) for item in selected_paths}
            endpoint_tail = []
            qualified_endpoint_paths = []
            for item in endpoint_paths:
                path = item["path"]
                if len(path) <= 3 or tuple(path) in selected_signatures:
                    continue
                features = item.get("anchor_features", {})
                if not (
                    features.get("start_matches_query_focus")
                    and features.get("end_matches_query_focus")
                ):
                    continue
                supports = [
                    self._select_edge_support(
                        self.graph.edges[path[i], path[i + 1]],
                        self.claim_confidence_threshold,
                    )
                    for i in range(len(path) - 1)
                ]
                if not all(support["support_tier"] == "A" for support in supports):
                    continue
                direction_ok = True
                for index, support in enumerate(supports):
                    if not support["directional"]:
                        continue
                    src = edge_source_node(
                        self.graph,
                        path[index],
                        path[index + 1],
                        source_id=self._support_source_id(
                            self.graph.edges[path[index], path[index + 1]], support
                        ),
                    )
                    if src is not None and str(src) != str(path[index]):
                        direction_ok = False
                        break
                if not direction_ok:
                    continue
                directional_hops = sum(bool(support["directional"]) for support in supports)
                evidence_pmids = {
                    str(support["selected_pmid"])
                    for support in supports
                    if support.get("selected_pmid")
                }
                qualified_endpoint_paths.append(
                    (directional_hops, len(evidence_pmids), item)
                )
            qualified_endpoint_paths.sort(
                key=lambda record: (
                    -record[0],
                    -record[1],
                    -record[2]["score"],
                    tuple(record[2]["path"]),
                )
            )
            for _directional_hops, _evidence_count, item in qualified_endpoint_paths:
                path = item["path"]
                endpoint_tail.append(item)
                selected_signatures.add(tuple(path))
                if len(endpoint_tail) >= 20:
                    break
            selected_paths.extend(endpoint_tail)
        if off_canvas_records and include_anchor_details:
            off_canvas_records.sort(key=lambda item: (-item["score"], tuple(item["path"])))
            selected_paths.extend(off_canvas_records[:40])
        if include_anchor_details:
            return selected_paths
        return [(item["path"], item["score"]) for item in selected_paths]

    def _format_path(self, path: list[str]) -> str:
        """Format a node sequence path into a readable string.

        Edges are annotated with [DIRECTIONAL] or [SYMMETRIC] so the LLM
        can immediately determine whether a path qualifies for Layer 3
        (Causal Biomedical Mechanism) reasoning. Stored evidence quotes are
        included so downstream generation can validate the relation instead
        of receiving an unauditable edge label alone.
        """
        descriptions = []
        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            u_name = self.graph.nodes[u].get("name", u)
            v_name = self.graph.nodes[v].get("name", v)
            edge_data = self.graph[u][v]
            support = self._select_edge_support(
                edge_data, self.claim_confidence_threshold
            )
            # A directional edge's true source/target is fixed at graph-build time
            # (edge_data["source_id"]) independent of which end the traversal
            # started from. Printing strictly in traversal order would otherwise
            # state some hops backwards (e.g. "BCR-ABL activates imatinib") purely
            # because the query anchored on the target node -- state it in its
            # recorded direction instead.
            source = edge_source_node(
                self.graph,
                u,
                v,
                edge_data,
                source_id=self._support_source_id(edge_data, support),
            )
            if support["directional"] and source is not None and str(source) != str(u):
                u_name, v_name = v_name, u_name
            directionality = "[DIRECTIONAL]" if support["directional"] else "[SYMMETRIC]"
            pmid = (
                f" [PMID:{support['selected_pmid']}]" if support["selected_pmid"] else ""
            )
            relations = f"{support['selected_relation']} {directionality}{pmid}"
            description = f"{u_name} --[{relations}]--> {v_name}"
            evidence = self._format_edge_evidence(
                edge_data,
                support=support,
                claim_confidence_threshold=self.claim_confidence_threshold,
            )
            if evidence:
                description += f' {{EVIDENCE: "{evidence}"}}'
            fingerprint = (
                self._sentence_fingerprint(support["selected_pmid"], support["selected_quote"])
                if self._shared_sentence_enabled()
                else None
            )
            if fingerprint:
                edge_key = generate_stable_id("\t".join(sorted((str(u), str(v)))))[:10]
                description += " " + self.SENTENCE_GROUP_PLACEHOLDER % (fingerprint, edge_key)
            if self._specificity_enabled():
                # How many independent papers report this hop: a multi-paper consensus
                # versus a single, unreplicated finding.
                papers = sorted(self._edge_papers(u, v))
                if len(papers) > 1:
                    shown = ", ".join(f"PMID:{p}" for p in papers[:5])
                    more = f", +{len(papers) - 5} more" if len(papers) > 5 else ""
                    description += f" {{SUPPORT: {len(papers)} papers: {shown}{more}}}"
                elif papers:
                    description += " {SUPPORT: 1 paper}"
            if support["conflicting_evidence"]:
                conflict_str = " vs ".join(
                    f"PMID:{c['pmid']} {c['relation']}({c['polarity']})"
                    for c in support["conflicting_evidence"]
                )
                description += f" {{CONFLICT: {conflict_str}}}"
            descriptions.append(description)

        return " | ".join(descriptions)

    # ------------------------------------------------------------------
    # Paths the user picked in Path Finder (docs/DESIGN_PATHS_TO_NEXIA_ZH.md)
    # ------------------------------------------------------------------
    MAX_SELECTED_PATHS = 10
    MAX_PRIMARY_SELECTED_PATHS = 3
    SELECTED_PATH_QUOTE_CHARS = 320

    SELECTED_PATH_RULES = (
        "USER-SELECTED PATH RULES:\n"
        "1. Discuss every path in USER-SELECTED PATHS, in order, written as "
        "`A —[relation]→ B —[relation]→ C` with the exact node names so each line stays clickable.\n"
        "2. Cite the PMID given for each hop. If a hop has no quote or is marked missing, "
        "say that this hop has no supporting sentence.\n"
        "3. Say in plain words what kind of path it is: one paper reports the whole chain; "
        "or the chain joins findings from different papers, which makes it a hypothesis to test "
        "rather than an established mechanism. Hops read off the same sentence count as one finding.\n"
        "4. Name the weakest hop and why. A chain is never stronger than its weakest hop: "
        "if any hop is an association, the whole chain is an association.\n"
        "5. Do not add hops, entities or directions that the block does not give.\n"
        "6. If a path has an 'Endpoints across all of PubMed' line, report it in one sentence: "
        "endpoints already studied together are a known pairing, not a new discovery (this "
        "collection only lacks the direct link); only endpoints never mentioned together may be "
        "called an unexplored pair.\n"
    )

    SELECTED_PATH_OVERVIEW_RULES = (
        "USER-SELECTED PATH RULES (OVERVIEW MODE):\n"
        "1. Analyze each PRIMARY path (P1–P{n_primary}) in order, written as "
        "`A —[relation]→ B —[relation]→ C` with exact node names so each line stays clickable; "
        "cite the PMID for each hop, state whether one paper reports the whole chain or it joins "
        "findings across papers (a hypothesis to test), and name the weakest hop and why.\n"
        "2. Do NOT write separate full paragraphs for SECONDARY paths; instead summarize them "
        "briefly in one compact comparison table or 2–3 concise bullets grouped by mechanism axis "
        "or evidence strength (noting variants of a primary axis and association-only chains), "
        "citing their given PMIDs.\n"
        "3. If a hop has no quote or is marked missing, say it has no supporting sentence. "
        "Hops read off the same sentence count as one finding. A chain is never stronger than "
        "its weakest hop (if any hop is an association, the whole chain is an association).\n"
        "4. Do not add hops, entities or directions that the block does not give.\n"
        "5. If a path has an 'Endpoints across all of PubMed' line, report it in one sentence: "
        "endpoints already studied together are a known pairing, not a new discovery (this "
        "collection only lacks the direct link); only endpoints never mentioned together may be "
        "called an unexplored pair.\n"
    )

    def _resolve_node_id(self, raw_id: object):
        """Graph node for an id sent by the browser (always a string there)."""
        if raw_id in self.graph:
            return raw_id
        by_str = getattr(self, "_node_by_str", None)
        if by_str is None or len(by_str) != self.graph.number_of_nodes():
            by_str = {str(n): n for n in self.graph.nodes}
            self._node_by_str = by_str
        return by_str.get(str(raw_id))

    def resolve_selected_path_nodes(self, paths: list | None) -> list[list]:
        """Graph node ids of each selected path (unresolvable ids are kept as None)."""
        resolved: list[list] = []
        for item in (paths or [])[: self.MAX_SELECTED_PATHS]:
            raw = item.get("raw") if isinstance(item, dict) else item
            if not isinstance(raw, list | tuple) or len(raw) < 2:
                continue
            resolved.append([self._resolve_node_id(r) for r in raw])
        return resolved

    def describe_selected_paths(self, paths: list | None) -> list[dict]:
        """Hop-by-hop evidence for paths the user picked in Path Finder.

        Every flag is computed from graph data, not judged by the model:
        ``single_paper_pmids`` (papers reporting every hop), ``cross_paper`` (no paper
        covers all hops), ``same_sentence`` (hops read off one sentence of one paper),
        ``weakest_hop`` and per-hop ``missing`` (edge or node no longer in the graph,
        e.g. after Undo).
        """
        described: list[dict] = []
        for item in (paths or [])[: self.MAX_SELECTED_PATHS]:
            raw = item.get("raw") if isinstance(item, dict) else item
            names_in = item.get("names") if isinstance(item, dict) else None
            if not isinstance(raw, list | tuple) or len(raw) < 2:
                continue
            nodes = [self._resolve_node_id(r) for r in raw]

            def node_name(i: int) -> str:
                node = nodes[i]
                if node is not None:
                    return str(self.graph.nodes[node].get("name", node))
                if isinstance(names_in, list) and i < len(names_in) and names_in[i]:
                    return str(names_in[i])
                return str(raw[i])

            hops: list[dict] = []
            for i in range(len(nodes) - 1):
                u, v = nodes[i], nodes[i + 1]
                hop = {
                    "index": i + 1,
                    "u": u,
                    "v": v,
                    "u_name": node_name(i),
                    "v_name": node_name(i + 1),
                    "reversed": False,
                }
                if u is None or v is None or not self.graph.has_edge(u, v):
                    hop.update(
                        missing=True,
                        relation=None,
                        directional=False,
                        pmid=None,
                        quote=None,
                        confidence=None,
                        pmids=[],
                        conflicts=[],
                        sentence_key=None,
                    )
                    hops.append(hop)
                    continue
                edge_data = self.graph[u][v]
                support = self._select_edge_support(edge_data, self.claim_confidence_threshold)
                source = edge_source_node(
                self.graph,
                u,
                v,
                edge_data,
                source_id=self._support_source_id(edge_data, support),
            )
                if support["directional"] and source is not None and str(source) != str(u):
                    hop["u_name"], hop["v_name"] = hop["v_name"], hop["u_name"]
                    hop["reversed"] = True
                hop.update(
                    missing=False,
                    relation=support["selected_relation"],
                    directional=bool(support["directional"]),
                    pmid=support["selected_pmid"],
                    quote=support["selected_quote"],
                    confidence=support["selected_confidence"],
                    pmids=sorted(self._edge_papers(u, v)),
                    conflicts=list(support["conflicting_evidence"] or []),
                    sentence_key=self._sentence_fingerprint(
                        support["selected_pmid"], support["selected_quote"]
                    ),
                )
                hops.append(hop)

            present = [h for h in hops if not h["missing"]]
            common: set[str] | None = None
            for h in present:
                papers = set(h["pmids"])
                common = papers if common is None else common & papers
            all_present = len(present) == len(hops)
            single_paper_pmids = sorted(common) if (all_present and common) else []
            cross_paper = bool(all_present and len(hops) >= 2 and not single_paper_pmids)

            groups: dict[str, list[int]] = {}
            for h in present:
                if h["sentence_key"]:
                    groups.setdefault(h["sentence_key"], []).append(h["index"])
            same_sentence = [
                {"hops": idx, "pmid": next(h["pmid"] for h in present if h["index"] == idx[0])}
                for idx in groups.values()
                if len(idx) > 1
            ]

            weakest = None
            if len(hops) >= 2:
                def weakness(h: dict) -> tuple:
                    conf = h["confidence"]
                    return (
                        0 if h["missing"] else 1,
                        1 if h["quote"] else 0,
                        1 if h["directional"] else 0,
                        conf if conf is not None else -1.0,
                    )

                w = min(hops, key=weakness)  # first hop wins ties
                if w["missing"]:
                    reason = "no edge in the current graph"
                elif not w["quote"]:
                    reason = "no supporting sentence stored"
                elif not w["directional"]:
                    reason = "association only"
                elif w["confidence"] is not None:
                    reason = f"lowest extraction confidence ({w['confidence']:.2f})"
                else:
                    reason = "no extraction confidence"
                weakest = {"hop": w["index"], "reason": reason}

            described.append(
                {
                    "names": [node_name(i) for i in range(len(nodes))],
                    "nodes": nodes,
                    "hops": hops,
                    "single_paper_pmids": single_paper_pmids,
                    "cross_paper": cross_paper,
                    "same_sentence": same_sentence,
                    "weakest_hop": weakest,
                    "source": item.get("source") if isinstance(item, dict) else None,
                }
            )
        return self._partition_selected_paths(described)

    @staticmethod
    def _selected_path_axis_nodes(path: dict) -> set[str]:
        """Intermediate node ids representing a path's axis (empty for 1-hop paths)."""
        nodes = path.get("nodes") or []
        span = nodes[1:-1] if len(nodes) > 2 else []
        return {str(n) for n in span if n is not None}

    @staticmethod
    def _selected_path_score(idx: int, path: dict) -> tuple:
        """Rank user-selected paths by objective graph evidence strength."""
        hops = path.get("hops") or []
        n_hops = max(len(hops), 1)
        all_present = 1 if hops and not any(h.get("missing") for h in hops) else 0
        all_directional = 1 if hops and all(h.get("directional") for h in hops) else 0
        single_paper = 1 if path.get("single_paper_pmids") else 0
        directional_ratio = sum(1 for h in hops if h.get("directional")) / n_hops
        quoted_ratio = sum(1 for h in hops if h.get("quote")) / n_hops
        confs = [h["confidence"] for h in hops if h.get("confidence") is not None]
        min_conf = min(confs) if confs else 0.0
        return (
            all_present,
            all_directional,
            single_paper,
            directional_ratio,
            quoted_ratio,
            min_conf,
            -len(hops),
            -idx,
        )

    def _partition_selected_paths(self, described: list[dict]) -> list[dict]:
        """Partition selected paths into Primary (deep hop-by-hop) and Secondary (brief summary).

        When 1–3 paths are selected, all paths stay Primary in their original order.
        When 4–10 paths are selected, up to MAX_PRIMARY_SELECTED_PATHS (3) diverse,
        strongest-evidence paths become Primary and the rest become Secondary, tagged
        with any intermediate axis shared with a Primary path.
        """
        if not described:
            return described
        if len(described) <= self.MAX_PRIMARY_SELECTED_PATHS:
            for p in described:
                p["tier"] = "primary"
                p["shared_axis_with"] = None
            return described

        ranked_indices = sorted(
            range(len(described)),
            key=lambda i: self._selected_path_score(i, described[i]),
            reverse=True,
        )
        primary_indices: list[int] = []
        used_axes: set[str] = set()
        for i in ranked_indices:
            if len(primary_indices) >= self.MAX_PRIMARY_SELECTED_PATHS:
                break
            nodes_i = described[i].get("nodes") or []
            if len(nodes_i) > 2:
                dedup_key = self._selected_path_axis_nodes(described[i])
            elif len(nodes_i) == 2:
                dedup_key = {f"edge:{min(str(nodes_i[0]), str(nodes_i[1]))}|{max(str(nodes_i[0]), str(nodes_i[1]))}"}
            else:
                dedup_key = set()
            if not dedup_key or dedup_key.isdisjoint(used_axes):
                primary_indices.append(i)
                used_axes.update(dedup_key)

        if len(primary_indices) < self.MAX_PRIMARY_SELECTED_PATHS:
            picked = set(primary_indices)
            for i in ranked_indices:
                if len(primary_indices) >= self.MAX_PRIMARY_SELECTED_PATHS:
                    break
                if i not in picked:
                    primary_indices.append(i)
                    picked.add(i)

        primary_set = set(primary_indices)
        primary_paths = [described[i] for i in primary_indices]
        secondary_paths = [p for idx, p in enumerate(described) if idx not in primary_set]

        primary_axis_records: list[tuple[int, set[str], dict[str, str]]] = []
        for k, p in enumerate(primary_paths, start=1):
            p["tier"] = "primary"
            p["shared_axis_with"] = None
            nodes = p.get("nodes") or []
            names = p.get("names") or []
            span_pairs = list(zip(nodes[1:-1], names[1:-1], strict=False)) if len(nodes) > 2 else []
            axis_ids = {str(n) for n, _ in span_pairs if n is not None}
            name_map = {str(n): str(nm) for n, nm in span_pairs if n is not None}
            primary_axis_records.append((k, axis_ids, name_map))

        for p in secondary_paths:
            p["tier"] = "secondary"
            sec_axis = self._selected_path_axis_nodes(p)
            overlaps: list[dict] = []
            if sec_axis:
                for k, pri_ids, pri_names in primary_axis_records:
                    overlap = sec_axis & pri_ids
                    if overlap:
                        overlaps.append({
                            "primary_index": k,
                            "shared_names": [
                                pri_names[nid] for nid in pri_names if nid in overlap
                            ],
                        })
            if len(overlaps) == 1:
                p["shared_axis_with"] = overlaps[0]
            elif len(overlaps) >= 2:
                p["shared_axis_with"] = {**overlaps[0], "all_overlaps": overlaps}
            else:
                p["shared_axis_with"] = None

        return primary_paths + secondary_paths

    def format_selected_paths_block(self, described: list[dict], include_rules: bool = True) -> str:
        """Render ``describe_selected_paths`` output as the USER-SELECTED PATHS prompt block."""
        if not described:
            return ""
        if any("tier" not in p for p in described):
            described = self._partition_selected_paths(list(described))

        primary_paths = [p for p in described if p.get("tier", "primary") == "primary"]
        secondary_paths = [p for p in described if p.get("tier") == "secondary"]
        overview_mode = bool(secondary_paths)

        if overview_mode:
            lines = [
                f"USER-SELECTED PATHS (overview mode — {len(primary_paths)} primary paths for deep "
                f"analysis, {len(secondary_paths)} secondary paths for brief summary):",
                "PRIMARY PATHS (analyze deeply, hop by hop):",
            ]
        else:
            lines = ["USER-SELECTED PATHS (chosen by the user in Path Finder; discuss each one):"]

        # Paths often share hops; print each quote once and point back to it.
        first_quote: dict[str, tuple[int, int]] = {}
        first_edge: dict[frozenset, tuple[int, int]] = {}

        def where(j_ref: int, i_ref: int, j_now: int) -> str:
            return f"Hop {i_ref}" if j_ref == j_now else f"P{j_ref} Hop {i_ref}"

        def path_kind_label(path: dict) -> str:
            hops = path["hops"]
            n_missing = sum(1 for h in hops if h["missing"])
            if n_missing:
                return f"incomplete: {n_missing} hop(s) no longer in the graph"
            if path["single_paper_pmids"]:
                shown = ", ".join(f"PMID:{p}" for p in path["single_paper_pmids"][:3])
                return f"single-paper chain: {shown} reports every hop"
            if len(hops) >= 2:
                return "cross-paper chain: no single paper reports every hop"
            return "single hop"

        for j, path in enumerate(primary_paths, start=1):
            hops = path["hops"]
            lines.append(f"P{j} [{len(hops)} hop{'s' if len(hops) != 1 else ''}; {path_kind_label(path)}]")
            glob = path.get("global_endpoints")
            if glob:
                a_name, c_name = path["names"][0], path["names"][-1]
                if glob["co_mentions"] == 0:
                    lines.append(
                        f"  Endpoints across all of PubMed (PubTator3): {a_name} and {c_name} "
                        "are never mentioned together (an unexplored pair)."
                    )
                else:
                    lines.append(
                        f"  Endpoints across all of PubMed (PubTator3): {a_name} and {c_name} "
                        f"appear together in {glob['co_mentions']} papers "
                        f"({glob['relations']} with an extracted relation), so this is a known pairing; "
                        "this collection only lacks a direct link."
                    )
            for h in hops:
                prefix = f"  Hop {h['index']}: "
                if h["missing"]:
                    lines.append(
                        f"{prefix}{h['u_name']} --[no edge in the current graph]--> {h['v_name']} "
                        "{EVIDENCE: none}"
                    )
                    continue
                tag = "DIRECTIONAL" if h["directional"] else "SYMMETRIC"
                pmid = f" [PMID:{h['pmid']}]" if h["pmid"] else ""
                line = f"{prefix}{h['u_name']} --[{h['relation']}, {tag}]--> {h['v_name']}{pmid}"
                if h["reversed"]:
                    line += " (recorded direction, opposite to the path order)"
                key = h["sentence_key"]
                edge = frozenset((str(h["u"]), str(h["v"])))
                if edge in first_edge:
                    line += f" {{EVIDENCE: (same hop as {where(*first_edge[edge], j)})}}"
                elif key and key in first_quote:
                    line += f" {{EVIDENCE: (same sentence as {where(*first_quote[key], j)})}}"
                elif h["quote"]:
                    quote = str(h["quote"])[: self.SELECTED_PATH_QUOTE_CHARS].replace('"', "'")
                    line += f' {{EVIDENCE: "{quote}"}}'
                else:
                    line += " {EVIDENCE: none (no supporting sentence stored)}"
                first_edge.setdefault(edge, (j, h["index"]))
                if key:
                    first_quote.setdefault(key, (j, h["index"]))
                others = [p for p in h["pmids"] if p != h["pmid"]]
                if others:
                    more = f", +{len(others) - 5} more" if len(others) > 5 else ""
                    line += " {ALSO: " + ", ".join(f"PMID:{p}" for p in others[:5]) + more + "}"
                if h["conflicts"]:
                    conflict = " vs ".join(
                        f"PMID:{c['pmid']} {c['relation']}({c['polarity']})" for c in h["conflicts"]
                    )
                    line += f" {{CONFLICT: {conflict}}}"
                lines.append(line)
            for group in path["same_sentence"]:
                hop_list = " and ".join(f"Hop {i}" for i in group["hops"])
                lines.append(
                    f"  Same sentence: {hop_list} are read off one sentence of "
                    f"PMID:{group['pmid']} (one finding)."
                )
            if path["weakest_hop"]:
                w = path["weakest_hop"]
                lines.append(f"  Weakest hop: Hop {w['hop']} ({w['reason']}).")

        if secondary_paths:
            lines.append(
                "SECONDARY PATHS (summarize briefly in one table or a few bullets; "
                "do not expand hop by hop):"
            )
            for j, path in enumerate(secondary_paths, start=len(primary_paths) + 1):
                hops = path["hops"]
                names = path.get("names") or []
                chain_parts = [names[0]] if names else []
                for idx_h, h in enumerate(hops):
                    nxt = names[idx_h + 1] if idx_h + 1 < len(names) else h.get("v_name", "")
                    if h.get("missing"):
                        chain_parts.append(f"--[no edge]--> {nxt}")
                    elif not h.get("directional"):
                        chain_parts.append(f"—[{h['relation']}]— {nxt}")
                    elif h.get("reversed"):
                        chain_parts.append(f"←[{h['relation']}]— {nxt}")
                    else:
                        chain_parts.append(f"—[{h['relation']}]→ {nxt}")
                chain_str = " ".join(chain_parts)
                meta_bits = [f"{len(hops)} hop{'s' if len(hops) != 1 else ''}", path_kind_label(path)]
                shared = path.get("shared_axis_with")
                if isinstance(shared, dict) and shared.get("all_overlaps"):
                    overlap_parts = [
                        f"'{', '.join(o.get('shared_names') or [])}' with P{o['primary_index']}"
                        for o in shared["all_overlaps"]
                        if o.get("primary_index") and o.get("shared_names")
                    ]
                    if overlap_parts:
                        meta_bits.append("shares " + ", ".join(overlap_parts))
                elif isinstance(shared, dict) and shared.get("primary_index"):
                    shared_lbl = ", ".join(shared.get("shared_names") or [])
                    if shared_lbl:
                        meta_bits.append(f"shares '{shared_lbl}' with P{shared['primary_index']}")
                pmids = list(
                    dict.fromkeys(
                        str(h["pmid"]) for h in hops if not h.get("missing") and h.get("pmid")
                    )
                )
                if pmids:
                    more = f" +{len(pmids) - 4} more" if len(pmids) > 4 else ""
                    meta_bits.append("PMIDs: " + ", ".join(f"PMID:{p}" for p in pmids[:4]) + more)
                if path.get("weakest_hop"):
                    w = path["weakest_hop"]
                    meta_bits.append(f"Weakest: Hop {w['hop']} ({w['reason']})")
                glob = path.get("global_endpoints")
                if glob and names:
                    if glob["co_mentions"] == 0:
                        meta_bits.append("PubMed global: unexplored pair")
                    else:
                        meta_bits.append(f"PubMed global: {glob['co_mentions']} co-mentions")
                lines.append(f"P{j}: {chain_str} [{'; '.join(meta_bits)}]")

        block = "\n".join(lines) + "\n"
        if include_rules:
            if overview_mode:
                block += self.SELECTED_PATH_OVERVIEW_RULES.format(n_primary=len(primary_paths))
            else:
                block += self.SELECTED_PATH_RULES
        return block

    @staticmethod
    def _empty_edge_support() -> dict:
        """Return the stable schema used when an expected graph edge is absent."""
        return {
            "selected_relation": "associated_with",
            "selected_pmid": None,
            "selected_quote": None,
            "selected_confidence": None,
            "directional": False,
            "support_tier": "C",
            "support_reasons": ["no_relation_support"],
            "conflicting_evidence": [],
        }

    @staticmethod
    def _detect_polarity_conflict(candidates: list[dict]) -> list[dict]:
        """Find PMIDs that report opposite regulatory direction for the same edge.

        ``_select_edge_support`` collapses every (PMID, relation) candidate down to
        one "winner" for the prompt, which previously made contradictory literature
        (e.g. one paper says A inhibits B, another says A activates B) invisible to
        the LLM -- it only ever saw the winning side. Surfacing the conflict here
        lets Layer 3 report it explicitly instead of silently picking one side.
        """
        polarity_by_pmid: dict[str, str] = {}
        for candidate in candidates:
            polarity = relation_polarity(candidate["selected_relation"])
            if polarity is None:
                continue
            pmid = candidate["selected_pmid"]
            if pmid is None:
                continue
            # A PMID may support multiple relations for the same edge; keep the
            # first unambiguous polarity seen for it rather than overwriting.
            polarity_by_pmid.setdefault(pmid, polarity)

        distinct_polarities = set(polarity_by_pmid.values())
        if len(distinct_polarities) < 2:
            return []

        conflicts = []
        for candidate in candidates:
            pmid = candidate["selected_pmid"]
            polarity = polarity_by_pmid.get(pmid)
            if polarity is None:
                continue
            conflicts.append(
                {
                    "pmid": pmid,
                    "relation": candidate["selected_relation"],
                    "polarity": polarity,
                }
            )
        # Deterministic order: sorted by PMID so output doesn't depend on dict/set iteration order.
        return sorted(conflicts, key=lambda item: (item["pmid"], item["relation"]))

    @staticmethod
    def _iter_edge_support_candidates(edge_data: dict) -> list[dict]:
        """Join relation, quote, and confidence maps at ``(PMID, relation)`` level.

        Graphs created by older import paths may contain only one or two of the
        three maps. Taking their union keeps those edges visible while making
        incompleteness explicit in ``support_tier`` and ``support_reasons``.
        """
        relations_map = edge_data.get("relations", {}) or {}
        evidence_map = edge_data.get("evidences", {}) or {}
        confidence_map = edge_data.get("confidences", {}) or {}
        mechanism_event_map = edge_data.get("mechanism_events", {}) or {}
        normalized_evidence_map = {
            str(pmid): {str(relation): value for relation, value in by_relation.items()}
            for pmid, by_relation in evidence_map.items()
            if isinstance(by_relation, dict)
        }
        normalized_confidence_map = {
            str(pmid): {str(relation): value for relation, value in by_relation.items()}
            for pmid, by_relation in confidence_map.items()
            if isinstance(by_relation, dict)
        }
        normalized_event_map = {
            str(pmid): {str(relation): value for relation, value in by_relation.items()}
            for pmid, by_relation in mechanism_event_map.items()
            if isinstance(by_relation, dict)
        }
        candidate_keys = set()

        for mapping in (relations_map, evidence_map, confidence_map):
            if not isinstance(mapping, dict):
                continue
            for pmid, values in mapping.items():
                if isinstance(values, dict):
                    candidate_keys.update((str(pmid), str(relation)) for relation in values)
                elif isinstance(values, (set, list, tuple)):
                    candidate_keys.update((str(pmid), str(relation)) for relation in values)
                elif isinstance(values, str) and mapping is relations_map:
                    candidate_keys.add((str(pmid), values))

        candidates = []
        for pmid, relation in sorted(candidate_keys):
            by_evidence = normalized_evidence_map.get(pmid, {})
            by_confidence = normalized_confidence_map.get(pmid, {})
            raw_quote = by_evidence.get(relation)
            quote = " ".join(str(raw_quote or "").split()) or None
            raw_confidence = by_confidence.get(relation)
            try:
                confidence = float(raw_confidence) if raw_confidence is not None else None
            except (TypeError, ValueError):
                confidence = None

            candidate = {
                    "selected_relation": relation,
                    "selected_pmid": pmid,
                    "selected_quote": quote,
                    "selected_confidence": confidence,
                    "directional": is_directional_relation(relation),
                    "quote_relation_aligned": bool(quote)
                    and relation_supported_by_text(quote, relation),
                }
            mechanism_event = normalized_event_map.get(pmid, {}).get(relation)
            if mechanism_event is not None:
                candidate["selected_mechanism_event"] = mechanism_event
            candidates.append(candidate)
        return candidates

    @classmethod
    def _support_source_id(cls, edge_data: dict, support: dict) -> str | None:
        """Resolve source_id for the winning edge support (mechanism_events -> claims -> edge)."""
        mech = support.get("selected_mechanism_event")
        if isinstance(mech, dict) and mech.get("source_id"):
            return mech["source_id"]
        pmid = support.get("selected_pmid")
        rel = support.get("selected_relation")
        if pmid and rel:
            return cls._pmid_relation_source_id(edge_data, str(pmid), str(rel))
        return None

    @classmethod
    def _select_edge_support(
        cls,
        edge_data: dict,
        claim_confidence_threshold: float = DEFAULT_CLAIM_CONFIDENCE_THRESHOLD,
    ) -> dict:
        """Select one deterministic, internally aligned evidence bundle for an edge."""
        candidates = cls._iter_edge_support_candidates(edge_data)
        if not candidates:
            return cls._empty_edge_support()

        def selection_key(candidate: dict) -> tuple:
            confidence = candidate["selected_confidence"]
            return (
                1 if candidate["quote_relation_aligned"] else 0,
                1 if candidate["selected_quote"] else 0,
                1 if confidence is not None else 0,
                1 if candidate["directional"] else 0,
                confidence if confidence is not None else -1.0,
            )

        # Candidates are lexically sorted, and max() retains the first item on
        # ties. This provides a deterministic PMID/relation tie-break without
        # allowing arbitrary insertion order to influence the result.
        selected = dict(max(candidates, key=selection_key))
        reasons = []
        if selected["selected_quote"]:
            reasons.append("quote_present")
        else:
            reasons.append("quote_missing")
        threshold = float(claim_confidence_threshold)
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("claim_confidence_threshold must be between 0 and 1")
        if selected["selected_confidence"] is not None:
            reasons.append("confidence_present")
            if selected["selected_confidence"] >= threshold:
                reasons.append(f"confidence_ge_{threshold:g}")
            else:
                reasons.append(f"confidence_below_{threshold:g}")
        else:
            reasons.append("confidence_missing")
        if selected["directional"]:
            reasons.append("directional_relation")
        else:
            reasons.append("symmetric_relation")
        reasons.append(
            "quote_relation_aligned"
            if selected["quote_relation_aligned"]
            else "quote_relation_mismatch"
        )

        # Tier A is safe for later claim-gate consideration. Tier B remains
        # useful retrieval context but lacks a quote or calibrated confidence.
        selected["support_tier"] = (
            "A"
            if selected["selected_quote"]
            and selected["selected_confidence"] is not None
            and selected["selected_confidence"] >= threshold
            and selected["quote_relation_aligned"]
            else "B"
        )
        selected["support_reasons"] = reasons
        selected["conflicting_evidence"] = cls._detect_polarity_conflict(candidates)
        return selected

    @classmethod
    def _format_edge_evidence(
        cls,
        edge_data: dict,
        max_chars: int = 320,
        support: dict | None = None,
        claim_confidence_threshold: float = DEFAULT_CLAIM_CONFIDENCE_THRESHOLD,
    ) -> str:
        """Return the canonical PMID-linked quote for an edge prompt payload."""
        if support is None:
            support = cls._select_edge_support(edge_data, claim_confidence_threshold)
        if not support["selected_quote"]:
            return ""
        confidence = support["selected_confidence"]
        confidence_text = f"; confidence={confidence:.3f}" if confidence is not None else ""
        return (
            f"PMID:{support['selected_pmid']}; relation={support['selected_relation']}"
            f"{confidence_text}; quote={support['selected_quote'][:max_chars]}"
        )

    def _summarize_relations(self, edge_data: dict) -> str:
        """Summarize relation types in an edge with supporting PMIDs.

        Appends [DIRECTIONAL] for mechanistic relations (inhibits, activates,
        etc.) and [SYMMETRIC] for co-occurrence/association edges.  This gives
        the downstream LLM an unambiguous signal for Layer 3 eligibility.
        """
        all_types = set()
        pmids = set()

        if "relations" in edge_data:
            for pmid, pmid_relations in edge_data["relations"].items():
                all_types.update(pmid_relations)
                pmids.add(pmid)

        if not all_types:
            type_str = "associated"
            directionality = "[SYMMETRIC]"
        else:
            sorted_types = sorted(all_types)
            type_str = ", ".join(sorted_types[:3])
            # Determine directionality based on primary relation type
            primary = Counter(sorted_types).most_common(1)[0][0] if sorted_types else "associated"
            directionality = "[DIRECTIONAL]" if is_directional_relation(primary) else "[SYMMETRIC]"

        # Add PMIDs
        if pmids:
            # Sort for deterministic output and limit to top 3
            sorted_pmids = sorted(pmids)[:3]
            pmid_str = ", ".join([f"PMID:{p}" for p in sorted_pmids])
            return f"{type_str} {directionality} [{pmid_str}]"

        return f"{type_str} {directionality}"
