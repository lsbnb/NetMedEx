from __future__ import annotations

import importlib
import io
import logging
import math
import os
import pickle
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from operator import itemgetter
from pathlib import Path
from typing import Literal

import networkx as nx

from netmedex.cell_type_ner import find_cell_type_annotations
from netmedex.graph_data import (
    NODE_COLOR_MAP,
    NODE_SHAPE_MAP,
    CommunityEdge,
    GraphEdge,
    GraphNode,
)
from netmedex.graph_schema import (
    CURRENT_GRAPH_SCHEMA_VERSION,
    CURRENT_NER_SCHEMA_VERSION,
    graph_schema_status,
)
from netmedex.headers import HEADERS
from netmedex.layout import (
    LAYOUT_MAX_NODES,
    force_directed_layout,
    layout_scale,
    positions_from_reference,
)
from netmedex.gene_ner import canonical_gene_symbol_for_entrez, find_gene_annotations
from netmedex.herbal_ner import find_herbal_formula_annotations
from netmedex.mechanism_event import build_mechanism_event
from netmedex.mirna_ner import find_mirna_annotations
from netmedex.npmi import normalized_pointwise_mutual_information
from netmedex.organelle_ner import find_organelle_annotations
from netmedex.pathway_ner import find_pathway_annotations
from netmedex.phenotype_ner import find_phenotype_annotations
from netmedex.pubtator_data import (
    PubTatorArticle,
    PubTatorCollection,
    PubTatorRelation,
    PubTatorRelationParser,
)
from netmedex.pubtator_graph_data import (
    PubTatorEdge,
    PubTatorNode,
    PubTatorNodeCollection,
)

try:
    from netmedex.semantic_re import SemanticRelationshipExtractor
except ImportError:
    # Semantic RE may not be available if dependencies are missing
    SemanticRelationshipExtractor = None
from netmedex.citation_fetcher import fetch_citation_counts
from netmedex.pubmed_metadata import enrich_articles_with_pubmed_metadata
from netmedex.utils import (
    LNCRNA_QUERY_TRIGGERS,
    MIRNA_QUERY_TRIGGERS,
    SNP_QUERY_TRIGGERS,
    generate_stable_id,
    is_lncrna_node,
    is_mirna_node,
    is_snp_node,
    mentions_category_generically,
)

MIN_EDGE_WIDTH = 1.0
MAX_EDGE_WIDTH = 20
# NPMI evidence guards (see netmedex/npmi.py): pairs co-mentioned in fewer
# articles score 0, and the score is scaled by support / (support + k).
NPMI_MIN_SUPPORT = 2
NPMI_SHRINKAGE = 1.0
# Question entities in at least this share of the retrieved articles are topic
# nodes: NPMI against them is damped by construction -- even a partner that
# only ever occurs with x scores at most log p(x) / log p(y), about 0.4 at
# p(x) = 0.2 (see _apply_topic_node_weights).
NPMI_TOPIC_MIN_SHARE = 0.2
NPMI_TOPIC_MIN_ARTICLES = 20


logger = logging.getLogger(__name__)


import re

_MIRNA_ARM_RE = re.compile(
    r"\b(?:hsa|mmu|rno|ptr)?[-\s]?(?:microrna|mirna|mir)[-\s]?\d+[a-z]?[- ]?(5p|3p)\b",
    re.IGNORECASE,
)
_MIRNA_PRECURSOR_RE = re.compile(
    r"\b(?:pre|pri)[-\s]?(?:microrna|mirna|mir)[-\s]?\d+[a-z]?\b",
    re.IGNORECASE,
)
_MIRNA_GENERIC_RE = re.compile(
    r"\b(?:hsa|mmu|rno|ptr)?[-\s]?(?:microrna|mirna|mir)[-\s]?\d+[a-z]?\b",
    re.IGNORECASE,
)


def classify_mirna_entity_resolution(name: str) -> tuple[str | None, bool]:
    """Classify a miRNA mention's arm resolution without collapsing 5p/3p arms.

    Returns ``(mirna_arm, arm_unresolved)``:
    - ``("5p", False)`` / ``("3p", False)`` for explicit mature arms (e.g. hsa-miR-21-5p)
    - ``("precursor", False)`` for explicit pre-/pri-miRNA mentions
    - ``(None, True)`` for generic miRNA mentions lacking 5p/3p (e.g. miR-21)
    - ``(None, False)`` for non-miRNA entities
    """
    text = str(name or "").strip()
    if not text:
        return None, False
    m_arm = _MIRNA_ARM_RE.search(text)
    if m_arm:
        return m_arm.group(1).lower(), False
    if _MIRNA_PRECURSOR_RE.search(text):
        return "precursor", False
    if _MIRNA_GENERIC_RE.search(text):
        return None, True
    return None, False


class PubTatorGraphBuilder:
    """Constructs a co-mention or BioREx relation network from PubTator3 articles.

    Call `add_article` or `add_collection` to ingest articles, then invoke
    and `build` once all articles have been added.

    A NetworkX `Graph` is maintained incrementally:

    * **Nodes** (`GraphNode`)
      * color/shape reflect semantic type (gene, disease, chemical, ...)
      * `pmids` stores every PubMed ID in which the concept appears
      * attributes such as `num_articles`, `weighted_num_articles`,
        community assignment (`parent`), and layout position (`pos`)
        are filled during `build`.
    * **Edges** (`GraphEdge`)
      * `relations` is a mapping `{pmid: {"co-mention", "Inhibits", ...}}`
      * statistical weights (frequency or NPMI) are calculated in `build`.
    * **Graph-level attributes**
      * `graph.graph["pmid_title"]` - `{pmid: title}`
      * `graph.graph["num_communities"]` - set after community detection.

    The typical workflow is:

    ```python
    builder = PubTatorGraphBuilder(node_type="all")
    builder.add_collection(collection)           # or builder.add_article(...)
    G = builder.build(
        pmid_weights={"12345678": 2.0},          # optional importance
        weighting_method="npmi",                 # or "freq"
        edge_weight_cutoff=2,                    # prune weak links (max weight = 20)
        community=True,                          # Louvain clustering
        max_edges=500                            # keep top-500 edges
    )
    ```

    Args:
        node_type (Literal["all", "mesh", "relation"]):
            Determines which annotations become nodes and which
            edges are created.
            * `"all"` - every PubTator annotation becomes a node and
              both co-mention and explicit-relation edges are added.
            * `"mesh"` - only MeSH terms become nodes; edge creation
              behaves like `"all"`.
            * `"relation"` - only MeSH terms appear as nodes *and*
              **only** BioREx-annotated relations are added as edges.
              Co-mention edges are skipped.
    """

    node_type: Literal["all", "mesh", "relation"]
    num_articles: int
    _mesh_only: bool
    graph: nx.Graph
    _updated: bool
    """Track whether any new articles are added"""

    def __init__(
        self,
        node_type: Literal["all", "mesh", "relation"],
        edge_method: Literal["co-occurrence", "semantic", "relation"] = "co-occurrence",
        llm_client=None,
        semantic_threshold: float = 0.5,
        progress_callback=None,
        fetch_citations: bool = False,
        verify_relations: bool = False,
        verifier_llm_client=None,
        merge_duplicates: bool = False,
        merge_concepts: bool = True,
    ) -> None:
        self.node_type = node_type
        # Merge nodes naming one concept under several ids (species orthologs,
        # GO/KEGG/HPO/MeSH duplicates) -- see netmedex/node_merge.py. Off by default.
        self.merge_duplicates = merge_duplicates
        # Same-name Disease / Phenotype / process / pathway nodes (MeSH vs the
        # HPO / GO ids our own NER adds) are always merged unless disabled.
        self.merge_concepts = merge_concepts
        self.edge_method = edge_method
        self._mesh_only = node_type in ("mesh", "relation")
        self.num_articles = 0
        # Question / query texts of the search (add_collection, build); they name
        # the topic nodes whose edges NPMI cannot weight (_apply_topic_node_weights).
        self.question_texts: list[str] = []
        self.graph = nx.Graph()
        self._updated = False
        self._is_built = False
        self.progress_callback = progress_callback
        self.fetch_citations = fetch_citations

        # Initialize semantic extractor if using semantic edge method
        self.semantic_extractor = None
        if edge_method == "semantic":
            if SemanticRelationshipExtractor is None:
                raise ImportError(
                    "SemanticRelationshipExtractor is not available. "
                    "Please ensure that all required dependencies are installed."
                )
            if llm_client is None:
                raise ValueError("LLM client is required for semantic edge method")
            self.semantic_extractor = SemanticRelationshipExtractor(
                llm_client,
                confidence_threshold=semantic_threshold,
                progress_callback=progress_callback,
                verify_relations=verify_relations,
                verifier_llm_client=verifier_llm_client,
            )
            logger.info(
                f"Semantic relationship extractor initialized (threshold: {semantic_threshold}, "
                f"verify_relations: {verify_relations})"
            )

        self._init_graph_attributes()

    def add_collection(
        self,
        collection: PubTatorCollection,
        query: str | None = None,
    ):
        use_mesh_vocabulary = HEADERS["use_mesh_vocabulary"] in collection.headers

        from netmedex.headers import PUBTATOR_QUERY_HEADER, QUERY_HEADER, parse_kv_headers

        kv = parse_kv_headers(collection.headers)
        self.add_question_texts(query, kv.get(QUERY_HEADER), kv.get(PUBTATOR_QUERY_HEADER))

        # Backfill missing publication years / journals via batch PubMed ESummary
        # (plain PubTator text omits dates; single fast request, fail-open offline).
        enriched_dates = enrich_articles_with_pubmed_metadata(collection.articles)
        if enriched_dates:
            logger.info(
                f"Enriched publication metadata (date/journal) for {enriched_dates}/{len(collection.articles)} articles"
            )

        # Fetch citation counts if requested
        if self.fetch_citations:
            n_articles = len(collection.articles)
            logger.info(f"Fetching citation counts for {n_articles} articles...")

            # Define a per-PMID progress relay callback
            _pcb = self.progress_callback

            def citation_progress_cb(current: int, total: int):
                if _pcb:
                    _pcb(current, total, "fetching citation counts", None)

            if _pcb:
                _pcb(0, n_articles, "fetching citation counts", None)

            pmid_list = [a.pmid for a in collection.articles]
            citation_counts = fetch_citation_counts(
                pmid_list, progress_callback=citation_progress_cb
            )
            articles_with_count = 0
            for article in collection.articles:
                if article.pmid in citation_counts:
                    if article.metadata is None:
                        article.metadata = {}
                    article.metadata["citation_count"] = citation_counts[article.pmid]
                    if citation_counts[article.pmid] > 0:
                        articles_with_count += 1

            # Store summary for the pipeline to report
            self._citation_summary = {
                "total": n_articles,
                "with_count": articles_with_count,
            }
            logger.info(
                f"Citation counts fetched: {articles_with_count}/{n_articles} articles have citation data."
            )

        if self.edge_method == "semantic" and self.semantic_extractor:
            # Optimized batch processing for semantic analysis
            nodes_map = {}
            for article in collection.articles:
                # Add nodes but skip edge creation
                nodes = self.add_article(
                    article, use_mesh_vocabulary=use_mesh_vocabulary, compute_edges=False
                )
                nodes_map[article.pmid] = nodes

            # Run parallel analysis
            provider = getattr(self.semantic_extractor.llm_client, "provider", "")
            model_name = str(getattr(self.semantic_extractor.llm_client, "model", "")).lower()
            max_workers = 8
            if provider == "google":
                # Rate limiting is handled automatically via 429 retry backoff in semantic_re.py.
                # Use high concurrency for paid accounts; free-tier will self-throttle on 429.
                max_workers = 8 if "pro" in model_name else 12
            elif provider == "openai":
                max_workers = 12
            elif provider == "local":
                # Large on-prem models commonly expose only one real generation slot,
                # so this stays conservative rather than assuming genuine parallelism.
                # Live-measured on a single-GPU Ollama endpoint (gpt-oss:120b, 8
                # articles): workers=1 took 734.8s; workers=2 took 599.0s (0/8 timeouts)
                # -- a modest ~19% speedup, not the ~2x a truly parallel backend would
                # give, consistent with requests mostly queuing for the same compute
                # rather than running concurrently. Still a net win with no observed
                # downside, so 2 is a safe default; going higher just lengthens that
                # queue without more real parallelism on typical single-GPU setups.
                # Operators with a batched vLLM/SGLang endpoint (genuine concurrent
                # capacity) can raise this further via NETMEDEX_SEMANTIC_WORKERS.
                max_workers = 2
            else:
                max_workers = 8
            configured_workers = os.getenv("NETMEDEX_SEMANTIC_WORKERS")
            if configured_workers:
                try:
                    max_workers = max(1, int(configured_workers.strip()))
                except ValueError:
                    logger.warning(
                        f"Invalid NETMEDEX_SEMANTIC_WORKERS={configured_workers!r}; "
                        f"using default max_workers={max_workers}."
                    )
            logger.info(
                f"Starting parallel semantic analysis for {len(collection.articles)} articles "
                f"(provider={provider or 'unknown'}, model={model_name or 'unknown'}, workers={max_workers})..."
            )
            semantic_edges = self.semantic_extractor.analyze_collection_relationships(
                collection.articles, nodes_map, max_workers=max_workers
            )
            self.graph.graph["semantic_stats"] = dict(self.semantic_extractor.last_run_stats)

            # Convert and add all edges
            pubtator_edges = self.semantic_extractor.convert_to_pubtator_edges(semantic_edges)
            self._add_edges(pubtator_edges)

            # Semantic extraction only surfaces a handful of LLM-judged
            # relationships per article (e.g. 2-12 out of 20-30 mentioned
            # entities) -- most mentioned entities, including ones the user
            # explicitly searched for, end up with zero edges and are later
            # stripped as isolated nodes. Give query-relevant entities a
            # fallback co-mention edge so they still appear.
            self._add_anchor_cooccurrence_fallback_edges(query)

        else:
            # Standard sequential processing. On large searches this takes tens of
            # seconds (~20 s for 1,100 articles), so report progress for the UI.
            n_articles = len(collection.articles)
            step = max(1, n_articles // 50)
            for i, article in enumerate(collection.articles, 1):
                self.add_article(article, use_mesh_vocabulary=use_mesh_vocabulary)
                if self.progress_callback and (i % step == 0 or i == n_articles):
                    self.progress_callback(i, n_articles, "extracting co-mentions", None)

    def add_article(
        self,
        article: PubTatorArticle,
        use_mesh_vocabulary: bool = False,
        compute_edges: bool = True,
    ) -> dict[str, PubTatorNode]:
        """Add an article to the graph

        Args:
            article: PubTator article with annotations
            use_mesh_vocabulary: If True, use MeSH vocabulary for node names
            compute_edges: If True, calculate and add edges immediately.
                          Set to False for batch processing.

        Returns:
            Dictionary of nodes created/updated from this article
        """
        if self._is_built:
            logger.warning(
                "Adding articles to an already built graph may cause edge weight inconsistency; resetting built state."
            )
            self._is_built = False

        self.num_articles += 1
        self._updated = True

        node_collection = PubTatorNodeCollection(
            mesh_only=self._mesh_only, use_mesh_vocabulary=use_mesh_vocabulary
        )
        for annotation in article.annotations:
            node_collection.add_node(annotation)

        # PubTator3's own NER has no biological_process/phenotype category, so mechanism and
        # phenotype endpoints (e.g. "osteoblast differentiation") never become nodes without this
        # step -- see netmedex/phenotype_ner.py.
        for annotation in find_phenotype_annotations(article.pmid, article.title, article.abstract):
            node_collection.add_node(annotation)

        # Likewise, PubTator3 has no named-pathway category (e.g. "PI3K/AKT signaling pathway") --
        # see netmedex/pathway_ner.py.
        for annotation in find_pathway_annotations(article.pmid, article.title, article.abstract):
            node_collection.add_node(annotation)

        # MicroRNAs, circRNAs, and non-coding RNAs (e.g. miR-133a-5p) -- see netmedex/mirna_ner.py.
        for annotation in find_mirna_annotations(
            article.pmid, article.title, article.abstract, article.annotations
        ):
            node_collection.add_node(annotation)
            article.annotations.append(annotation)

        # Primary cells, immune cell subsets, stem cells, and extracellular vesicles -- see netmedex/cell_type_ner.py.
        for annotation in find_cell_type_annotations(
            article.pmid, article.title, article.abstract, article.annotations
        ):
            node_collection.add_node(annotation)
            article.annotations.append(annotation)

        # Cellular organelles and subcellular components (mitochondria, ER, lysosomes) -- see netmedex/organelle_ner.py.
        for annotation in find_organelle_annotations(
            article.pmid, article.title, article.abstract, article.annotations
        ):
            node_collection.add_node(annotation)
            article.annotations.append(annotation)

        # Approved HGNC human gene symbols missed by PubTator3 NER (e.g. METTL3 -> 56339_Gene)
        # -- deterministic, case-sensitive dictionary gap-fill (see netmedex/gene_ner.py).
        for annotation in find_gene_annotations(
            article.pmid, article.title, article.abstract, article.annotations
        ):
            node_collection.add_node(annotation)
            article.annotations.append(annotation)

        # Kampo & TCM herbal formulas missed by PubTator3 Chemical NER (e.g. Ninjin-yoei-to (NYT))
        # -- see netmedex/herbal_ner.py.
        herbal_anns, herbal_aliases = find_herbal_formula_annotations(
            article.pmid, article.title, article.abstract, article.annotations
        )
        for annotation in herbal_anns:
            node_collection.add_node(annotation)
            article.annotations.append(annotation)
        if herbal_aliases:
            for pnode in node_collection.nodes.values():
                if pnode.mesh in herbal_aliases:
                    pnode.aliases.update(herbal_aliases[pnode.mesh])

        edges = []

        # Edge creation based on selected method
        # Edge creation based on selected method
        if compute_edges:
            if self.edge_method == "co-occurrence":
                # Co-occurrence method: create edges for all co-occurring entities
                edges += self._create_complete_graph_edges(
                    list(node_collection.nodes.keys()), article.pmid
                )

            elif self.edge_method == "semantic":
                # Semantic analysis method: use LLM to identify meaningful relationships
                # Only use semantic edges, do not add BioREx relations
                edges += self._create_semantic_edges(
                    article, node_collection.nodes, self.num_articles
                )

            elif self.edge_method == "relation":
                # Relation-only method: only use BioREx annotated relations
                edges += self._create_relation_edges(
                    list(node_collection.mesh_nodes.keys()), article.relations
                )

        self._add_attributes(article)
        self._add_nodes(node_collection.nodes)
        self._add_study_species_context(article, node_collection.nodes)
        self._add_edges(edges)

        return node_collection.nodes

    def add_question_texts(self, *texts: str | None) -> None:
        for text in texts:
            if text and str(text).strip() and str(text) not in self.question_texts:
                self.question_texts.append(str(text))

    def build(
        self,
        pmid_weights: dict[str, int | float] | None = None,
        weighting_method: Literal["freq", "npmi"] = "freq",
        edge_weight_cutoff: int = 0,
        community: bool = True,
        max_edges: int = 0,
        with_layout: bool = True,
        question_texts: list[str] | None = None,
    ):
        """Build the co-mention network with edge weights

        Args:
            pmid_weights (dict[str, int | float], optional):
                The weight (importance) of each article.
            weighting_method (Literal["freq", "npmi"], optional):
                Method used for calculating edge weights. Defaults to "freq".
            edge_weight_cutoff (int, optional):
                For removing edges with weights below the cutoff. Defaults to 0.
            community (bool, optional):
                Whether to apply the community detection method. Defaults to True.
            max_edges (int, optional):
                For keep top [max_edges] edges sorted descendingly by edge weights. Defaults to 0.
            question_texts (list[str], optional):
                Further question / query texts (e.g. the LLM-converted PubTator3
                query), added to those given to `add_collection`.
        """
        self.add_question_texts(*(question_texts or []))

        if self.num_articles == 0:
            logger.warning("PubTatorGraphBuilder.build called with 0 articles; returning empty graph.")
            return self.graph

        if self._is_built and not self._updated:
            logger.warning(
                "PubTatorGraphBuilder.build called again on an already built graph without new articles; "
                "returning existing graph to avoid redundant and destructive edge pruning."
            )
            return self.graph

        self._build_nodes(pmid_weights)
        if self.merge_duplicates or self.merge_concepts:
            from netmedex.node_merge import merge_duplicate_nodes

            concepts_only = not self.merge_duplicates
            stats = merge_duplicate_nodes(self.graph, concepts_only=concepts_only)
            stats["scope"] = "concepts" if concepts_only else "all"
            self.graph.graph["merge_duplicates"] = stats
            logger.info(f"Merged duplicate nodes: {stats}")
            if stats["nodes_removed"]:
                self._build_nodes(pmid_weights)  # article counts of the merged nodes
        self._build_edges(pmid_weights, weighting_method)

        self._remove_edges_by_weight(self.graph, edge_weight_cutoff)
        self._remove_edges_by_rank(self.graph, max_edges)

        self._check_graph_properties(self.graph)

        if community:
            self._set_network_communities(self.graph)

        # Remove isolated nodes and set layout AFTER community detection
        # (Community detection removes inter-community edges, which can create new isolates)
        self._remove_isolated_nodes(self.graph)
        # The web app lays out the filtered graph in rebuild_graph and passes
        # with_layout=False: laying out the unfiltered graph here took 27 s of a
        # 62 s build on a 3,281-node search and was never shown.
        if with_layout:
            self._set_network_layout(self.graph)

        self._log_graph_info()
        self._updated = False
        self._is_built = True

        return self.graph

    @staticmethod
    def normalize_graph_ids(graph: nx.Graph):
        """Enforce stable hash-based IDs for all nodes and edges in the graph"""
        is_comm = graph.graph.get("num_communities", 0) > 0
        suffix = "_comm" if is_comm else ""

        for node_id, data in graph.nodes(data=True):
            if str(node_id).startswith("c") and str(node_id)[1:].isdigit():
                data["_id"] = generate_stable_id(f"comm_node_{node_id}")
            else:
                data["_id"] = generate_stable_id(f"node_{node_id}{suffix}")
                if data.get("parent"):
                    # The parent is a community node like 'c0', so we must convert it to its stable ID
                    data["parent"] = generate_stable_id(f"comm_node_{data['parent']}")

        for u, v, data in graph.edges(data=True):
            if data.get("type") == "community":
                if "_id" not in data:
                    data["_id"] = generate_stable_id(f"comm_edge_{u}_{v}")
            else:
                # Catch all regular edges (co-mention, semantic, etc.)
                data["_id"] = generate_stable_id(f"edge_{u}_{v}{suffix}")

    def _build_nodes(self, pmid_weights: dict[str, int | float] | None = None):
        # Apply stable IDs first
        self.normalize_graph_ids(self.graph)

        for node_id, data in self.graph.nodes(data=True):
            # Display name: the form used by the most articles (ties: longer, then
            # alphabetical). It used to be whichever article happened to be added
            # first, e.g. sorafenib shown as "sora". The other forms stay aliases.
            votes = data.pop("name_votes", None)
            if votes:
                data["name"] = max(votes.items(), key=lambda kv: (kv[1], len(kv[0]), kv[0]))[0]

            # Defensive check: ensure 'pmids' exists
            if "pmids" not in data:
                logger.warning(
                    f"Node {node_id} missing 'pmids' field, skipping num_articles calculation"
                )
                data["num_articles"] = 0
                data["weighted_num_articles"] = 0
                continue

            data["num_articles"] = len(data["pmids"])
            if pmid_weights is not None:
                data["weighted_num_articles"] = round(
                    sum([pmid_weights.get(pmid, 1) for pmid in data["pmids"]]), 2
                )
            else:
                data["weighted_num_articles"] = data["num_articles"]

    def _build_edges(
        self,
        pmid_weights: dict[str, int | float] | None,
        weighting_method: Literal["npmi", "freq"],
    ):
        # Apply stable IDs to edges
        self.normalize_graph_ids(self.graph)

        def weight_of(pmids) -> float:
            if pmid_weights is None:
                return len(pmids)
            return sum(pmid_weights.get(pmid, 1) for pmid in pmids)

        # NPMI is document-level: every count is "articles mentioning ...", in the
        # same unit as N. With citation weights N is the summed weight of all
        # articles, not the article count (else p(x) could exceed 1).
        all_pmids = self.graph.graph.get("pmid_title") or {}
        corpus_size = weight_of(all_pmids) if len(all_pmids) == self.num_articles else self.num_articles

        # Update attributes for edges
        for u, v, data in self.graph.edges(data=True):
            data["num_relations"] = len(data["relations"])
            if pmid_weights is not None:
                data["weighted_num_relations"] = round(weight_of(data["relations"]), 2)
            else:
                data["weighted_num_relations"] = data["num_relations"]

            # The joint count is the articles mentioning both entities, like the
            # marginals -- not the articles where the LLM (semantic) or BioREx
            # (relation) found a relation, which undercounts co-occurrence and
            # biased NPMI downwards. For co-occurrence edges the two are equal.
            co_pmids = set(self.graph.nodes[u].get("pmids") or ()) & set(
                self.graph.nodes[v].get("pmids") or ()
            )
            co_pmids |= {p for p in data["relations"] if isinstance(p, str)}
            data["num_comention_articles"] = len(co_pmids)
            data["_comention_weight"] = weight_of(co_pmids)
            # A semantic edge is a relation stated in the text, so one article is
            # evidence; the two-article minimum is a guard against chance
            # co-mention and zeroed 604 of 740 edges of a 50-article semantic
            # graph (the NPMI view's 0.3 cutoff then showed 12 nodes). Shrinkage
            # still keeps one-article relations at <= 0.5, below better-supported ones.
            semantic = data.get("type") == "semantic"
            data["npmi"] = normalized_pointwise_mutual_information(
                n_x=self.graph.nodes[u]["weighted_num_articles"],
                n_y=self.graph.nodes[v]["weighted_num_articles"],
                n_xy=data["_comention_weight"],
                N=corpus_size,
                n_threshold=1 if semantic else 2,
                support=len(co_pmids),
                min_support=1 if semantic else NPMI_MIN_SUPPORT,
                shrinkage=NPMI_SHRINKAGE,
            )

        self._apply_topic_node_weights()

        # Calculate scaled weights
        self.recalculate_edge_weights(self.graph, weighting_method)

    def _apply_topic_node_weights(self):
        """Weight the edges of topic nodes by relative co-mention, not NPMI.

        N is the retrieved articles, so an entity the search asked for is in
        most of them (Alzheimer's disease in 92-98 % of an Alzheimer search):
        p(x) near 1, p(x, y) near p(y), and NPMI near 0 with every partner, so
        all of its edges fell below the default NPMI cutoff. Topic nodes are the
        entities named in the question / query (whole-word match, see
        question_focus.find_question_anchors) that are in at least
        NPMI_TOPIC_MIN_SHARE of the articles. Frequent entities the question does
        not name ("cancer", "patients") keep plain NPMI; without a question
        there are no topic nodes. Its edges are scored
        instead by how often the partner co-occurs with it relative to its most
        co-mentioned partner, on a log scale:
            log(1 + c_xy) / log(1 + max_y' c_xy')
        which ranks partners by P(y | x) and maps the strongest to 1. Pairs below
        NPMI_MIN_SUPPORT still score 0; an edge keeps the higher of its two
        scores. The raw NPMI is kept as ``npmi_raw``.
        """
        total = self.num_articles
        topic = {}
        if total >= NPMI_TOPIC_MIN_ARTICLES and self.question_texts:
            from netmedex.question_focus import find_question_anchors

            for node in find_question_anchors(self.graph, self.question_texts):
                share = (self.graph.nodes[node].get("num_articles") or 0) / total
                if share >= NPMI_TOPIC_MIN_SHARE:
                    topic[node] = share

        best = {node: 0.0 for node in topic}
        for u, v, data in self.graph.edges(data=True):
            for node in (u, v):
                if node in best and data["num_comention_articles"] >= NPMI_MIN_SUPPORT:
                    best[node] = max(best[node], data["_comention_weight"])

        for u, v, data in self.graph.edges(data=True):
            count = data.pop("_comention_weight")
            hubs = [n for n in (u, v) if n in topic]
            if not hubs:
                continue
            data["npmi_raw"] = data["npmi"]
            score = 0.0
            if data["num_comention_articles"] >= NPMI_MIN_SUPPORT:
                score = max(
                    math.log1p(count) / math.log1p(best[h]) for h in hubs if best[h] > 0
                )
            data["npmi"] = round(max(data["npmi"], score), 6)
            data["npmi_basis"] = "topic-relative co-mention"

        self.graph.graph["npmi_topic_nodes"] = [
            {"name": str(self.graph.nodes[n].get("name") or n), "share": round(s, 3)}
            for n, s in sorted(topic.items(), key=lambda kv: (-kv[1], str(kv[0])))
        ]

    @staticmethod
    def recalculate_edge_weights(
        graph: nx.Graph, weighting_method: Literal["freq", "npmi"] = "freq"
    ):
        """Recalculate edge weights and widths based on selected method"""
        graph.graph["weighting_method"] = weighting_method
        # Calculate scaled weights
        if weighting_method == "npmi":
            edge_weights = nx.get_edge_attributes(graph, "npmi")
            scale_factor = MAX_EDGE_WIDTH
        else:  # freq
            edge_weights = nx.get_edge_attributes(graph, "weighted_num_relations")

            if not edge_weights:
                return

            max_weight = max(edge_weights.values())
            scale_factor = min(MAX_EDGE_WIDTH / max_weight, 1) if max_weight > 0 else 1

        # Update scaled weights for edges
        for edge, weight in edge_weights.items():
            scaled_weight = round(max(weight * scale_factor, 0.0), 2)
            if graph.has_edge(*edge):
                graph.edges[edge].update(
                    {
                        "edge_weight": scaled_weight,
                        "edge_width": max(scaled_weight, MIN_EDGE_WIDTH),
                    }
                )

    @staticmethod
    def _remove_edges_by_weight(
        graph: nx.Graph, edge_weight_cutoff: int | float | list[int | float]
    ):
        to_remove = []

        # Determine min/max cutoffs
        if isinstance(edge_weight_cutoff, (list, tuple)):
            min_cut = edge_weight_cutoff[0]
            max_cut = edge_weight_cutoff[1]
        else:
            min_cut = edge_weight_cutoff
            max_cut = float("inf")

        # Under "freq" the cutoff means supporting papers. edge_width is rescaled so
        # the strongest edge is MAX_EDGE_WIDTH wide, which made the same cutoff mean
        # ~10% of the top edge's paper count on a large corpus (default 2 kept 163 of
        # 192k edges on 36k articles); for graphs whose strongest edge has <= 20
        # papers nothing is rescaled, so their behaviour is unchanged. An upper
        # bound at the slider's maximum means "no upper bound".
        by_papers = graph.graph.get("weighting_method", "freq") == "freq"
        if max_cut >= MAX_EDGE_WIDTH:
            max_cut = float("inf")
        for u, v, edge_attrs in graph.edges(data=True):
            width = edge_attrs.get("edge_width", 1.0)
            if by_papers:
                width = edge_attrs.get("weighted_num_relations", width)
            # Filter: Check if outside the range [min_cut, max_cut]
            if width < min_cut or width > max_cut:
                to_remove.append((u, v))
        graph.remove_edges_from(to_remove)

    @staticmethod
    def _remove_edges_by_confidence(graph: nx.Graph, min_confidence: float):
        """Remove semantic edges whose maximum confidence score is below min_confidence."""
        if min_confidence <= 0.0:
            return
        to_remove = []
        for u, v, edge_attrs in graph.edges(data=True):
            confidences = edge_attrs.get("confidences")
            if confidences and isinstance(confidences, dict):
                max_conf = 0.0
                for pmid_map in confidences.values():
                    if isinstance(pmid_map, dict):
                        for c_val in pmid_map.values():
                            if isinstance(c_val, (int, float)) and c_val > max_conf:
                                max_conf = c_val
                if max_conf < min_confidence:
                    to_remove.append((u, v))
        graph.remove_edges_from(to_remove)

    @staticmethod
    def find_query_anchor_nodes(graph: nx.Graph, query: str | None) -> set:
        """Identify nodes that correspond to a term in the original build query.

        Matches are either literal/alias-based (the node's name or alias appears in the query text)
        or category-based (a generic mention like "microRNA" or "SNP" expands to every
        matching entity node, mirroring the expansion GraphRetriever performs
        for RAG retrieval). Used only to exempt query-relevant nodes/edges from
        the *automatic* interactive-rendering safety caps below -- never from
        the user-adjustable weight-cutoff or node-degree filters, which must
        stay fully user-controlled.
        """
        if not query:
            return set()
        query_lower = str(query).lower()
        # Only a generic family mention expands to the whole category; "miRNA-155"
        # names one entity and is handled by literal/alias matching below.
        mirna_query = mentions_category_generically(query_lower, MIRNA_QUERY_TRIGGERS)
        snp_query = mentions_category_generically(query_lower, SNP_QUERY_TRIGGERS)
        lncrna_query = mentions_category_generically(query_lower, LNCRNA_QUERY_TRIGGERS)

        anchors = set()
        for node_id, data in graph.nodes(data=True):
            name = data.get("name")
            aliases = data.get("aliases")
            node_type = data.get("type")

            names_to_check = []
            if name:
                names_to_check.append(str(name).lower())
            if aliases:
                if isinstance(aliases, (set, list)):
                    names_to_check.extend(str(a).lower() for a in aliases if a)
                elif isinstance(aliases, str):
                    names_to_check.append(aliases.lower())

            # 1. Literal / Alias match with query
            if any(len(n) >= 3 and n in query_lower for n in names_to_check):
                anchors.add(node_id)
            # 2. Category match for microRNA
            elif mirna_query and is_mirna_node(name, aliases=aliases, node_type=node_type):
                anchors.add(node_id)
            # 3. Category match for SNP / genomic mutations
            elif snp_query and is_snp_node(name, aliases=aliases, node_type=node_type):
                anchors.add(node_id)
            # 4. Category match for lncRNA / long non-coding RNA
            elif lncrna_query and is_lncrna_node(name, aliases=aliases, node_type=node_type):
                anchors.add(node_id)
        return anchors

    def _add_anchor_cooccurrence_fallback_edges(self, query: str | None):
        """Give query-relevant entities left isolated by semantic extraction a
        fallback co-mention edge, so they still appear in the built graph.

        Semantic-analysis edge extraction has the LLM surface only the
        relationships it judges most meaningful per article (commonly a
        handful out of 20-30 mentioned entities) rather than connecting every
        mentioned entity. An entity the user explicitly searched for (e.g. a
        specific miRNA) can therefore end up with zero edges and be silently
        stripped as an isolated node -- unrelated to, and not fixable by, the
        render-time safety-cap exemption `find_query_anchor_nodes` was
        originally added for, since these nodes never had an edge to begin
        with.

        For each isolated anchor node, add a plain co-mention edge to another
        anchor node that shares a source article with it (mirroring
        `_create_complete_graph_edges`'s co-occurrence edges). Tagged
        `type="node"` so it renders with the existing dashed/undirected style
        and is never confused with a real LLM-extracted semantic claim.
        """
        anchors = self.find_query_anchor_nodes(self.graph, query)
        if len(anchors) < 2:
            return

        isolated_anchors = [n for n in anchors if self.graph.degree(n) == 0]
        if not isolated_anchors:
            return
        connectable_anchors = [n for n in anchors if n not in isolated_anchors]
        if not connectable_anchors:
            return

        new_edges: list[PubTatorEdge] = []
        for node_id in isolated_anchors:
            node_pmids = set(self.graph.nodes[node_id].get("pmids") or [])
            if not node_pmids:
                continue
            for other_id in connectable_anchors:
                other_pmids = set(self.graph.nodes[other_id].get("pmids") or [])
                for pmid in node_pmids & other_pmids:
                    n1, n2 = sorted((node_id, other_id))
                    new_edges.append(PubTatorEdge(n1, n2, pmid, "co-mention"))

        if not new_edges:
            return

        added_pairs = {tuple(sorted((e.node1_id, e.node2_id))) for e in new_edges}
        self._add_edges(new_edges)
        for u, v in added_pairs:
            if self.graph.has_edge(u, v):
                self.graph.edges[u, v]["type"] = "node"

    @staticmethod
    def _remove_edges_by_rank(
        graph: nx.Graph, max_edges: int, protected_nodes: set | None = None
    ):
        if max_edges <= 0:
            return

        if graph.number_of_edges() > max_edges:
            protected_nodes = protected_nodes or set()

            def is_anchor_edge(edge):
                u, v, _ = edge
                return u in protected_nodes or v in protected_nodes

            # Anchor-protected edges get first claim on the edge budget (still
            # ranked among themselves by weight), then remaining budget is
            # filled by global weight rank as before. The kept-edge count
            # never exceeds max_edges, so the browser-safety guarantee this
            # cap exists for always holds.
            edges = sorted(
                # u, v, data
                graph.edges(data=True),
                key=lambda x: (not is_anchor_edge(x), -x[2]["edge_weight"]),
            )

            if protected_nodes:
                num_anchor_edges = sum(1 for edge in edges if is_anchor_edge(edge))
                if num_anchor_edges > max_edges:
                    logger.warning(
                        "Anchor-protected edges (%d) exceed the interactive edge "
                        "budget (%d); lowest-weight anchor edges will still be pruned.",
                        num_anchor_edges,
                        max_edges,
                    )

            for edge in edges[max_edges:]:
                graph.remove_edge(edge[0], edge[1])

    @staticmethod
    def _remove_isolated_nodes(graph: nx.Graph):
        graph.remove_nodes_from(list(nx.isolates(graph)))

    @staticmethod
    def _check_graph_properties(graph: nx.Graph):
        num_selfloops = nx.number_of_selfloops(graph)
        if num_selfloops != 0:
            logger.warning(f"[Error] Find {num_selfloops} selfloops")

    @staticmethod
    def _set_network_layout(graph: nx.Graph, reference_pos: dict | None = None):
        """Store seeded initial positions in the ``pos`` node attribute.

        With ``reference_pos`` (a layout of a larger graph containing this one),
        positions are reused so filtered views keep the same picture.
        """
        if reference_pos:
            pos = positions_from_reference(graph, reference_pos)
        elif graph.number_of_nodes() > LAYOUT_MAX_NODES:
            # O(n^2) force layout is too slow here (CLI exports of large graphs);
            # keep the previous instant circular layout.
            pos = nx.circular_layout(graph, scale=layout_scale(graph))
        else:
            pos = force_directed_layout(graph)
        nx.set_node_attributes(graph, pos, "pos")

    @staticmethod
    def _set_network_communities(graph: nx.Graph, seed: int = 1):
        # Prevent ZeroDivisionError if graph has no edges
        if graph.number_of_edges() == 0:
            return

        communities = nx.community.louvain_communities(graph, seed=seed, weight="edge_weight")  # type: ignore
        # If community detection yields a single community, keep original graph untouched.
        # Creating one giant compound node degrades readability without adding information.
        if len(communities) <= 1:
            graph.graph["num_communities"] = 0
            return

        community_labels = set()
        for c_idx, community in enumerate(communities):
            # Find highest degree node in community
            highest_degree_node = max(
                graph.degree(community, weight="edge_weight"),  # type: ignore
                key=itemgetter(1),
            )[0]

            community_node = f"c{c_idx}"
            community_labels.add(community_node)

            # Copy attributes from highest degree node
            source_attrs = graph.nodes[highest_degree_node].copy()

            # Ensure all required fields exist with safe defaults
            # Community nodes inherit most attributes but need specific overrides
            community_attrs = {
                "_id": community_node,  # Override with community ID
                "color": source_attrs.get("color", "#dd4444"),
                "label_color": "#dd4444",  # Community nodes have red labels
                "shape": source_attrs.get("shape", "ELLIPSE"),
                "type": source_attrs.get("type", "Unknown"),
                "mesh": source_attrs.get("mesh", ""),
                "name": source_attrs.get("name", f"Community {c_idx}"),
                "pmids": source_attrs.get("pmids", set()),  # Use source pmids or empty set
                "num_articles": source_attrs.get("num_articles", 0),
                "weighted_num_articles": source_attrs.get("weighted_num_articles", 0),
                "marked": False,
                "parent": None,
                "pos": source_attrs.get("pos", None),
            }

            node_data = GraphNode(**community_attrs)
            graph.add_node(community_node, **asdict(node_data))

            for node in community:
                graph.nodes[node]["parent"] = community_node

        graph.graph["num_communities"] = len(community_labels)

        # Gather edges between communities
        inter_edge_weight = defaultdict(float)
        inter_edge_pmids = defaultdict(dict)
        to_remove = []
        intra_count = 0
        for u, v, attrs in graph.edges(data=True):
            if (c_0 := graph.nodes[u]["parent"]) != (c_1 := graph.nodes[v]["parent"]):
                if c_0 is None or c_1 is None:
                    continue
                to_remove.append((u, v))
                community_edge = tuple(sorted([c_0, c_1]))
                inter_edge_weight[community_edge] += attrs["edge_weight"]
                if attrs.get("relations"):
                    inter_edge_pmids[community_edge].update(attrs["relations"])
            else:
                intra_count += 1

        graph.remove_edges_from(to_remove)
        logger.info(
            f"Community view: Kept {intra_count} intra-community edges, removed {len(to_remove)} inter-community edges."
        )
        for (c_0, c_1), weight in inter_edge_weight.items():
            # Log-adjusted weight for balance
            try:
                weight = math.log(weight) * 5
                weight = 0.0 if weight < 0.0 else weight
            except ValueError:
                weight = 0.0
            pmids = set(inter_edge_pmids[(c_0, c_1)])
            edge_data = CommunityEdge(
                _id=generate_stable_id(f"comm_{c_0}_{c_1}"),
                type="community",
                edge_weight=weight,
                edge_width=max(weight, MIN_EDGE_WIDTH),
                pmids=set(pmids),
            )
            graph.add_edge(c_0, c_1, **asdict(edge_data))

    def _log_graph_info(self):
        logger.info(f"# articles: {len(self.graph.graph['pmid_title'])}")
        if num_communities := self.graph.graph.get("num_communities", 0):
            logger.info(f"# communities: {num_communities}")
        logger.info(f"# nodes: {self.graph.number_of_nodes() - num_communities}")
        logger.info(f"# edges: {self.graph.number_of_edges()}")

    def _create_complete_graph_edges(
        self, node_ids: Sequence[str], pmid: str
    ) -> list[PubTatorEdge]:
        """Build co-mention edges for all given nodes

        Assuming that all nodes are in the same article.
        """
        edges: list[PubTatorEdge] = []
        for i in range(len(node_ids) - 1):
            for j in range(i + 1, len(node_ids)):
                # Node1 and Node2 always follow alphabetical order
                if node_ids[i] <= node_ids[j]:
                    edge = PubTatorEdge(node_ids[i], node_ids[j], pmid, "co-mention")
                else:
                    edge = PubTatorEdge(node_ids[j], node_ids[i], pmid, "co-mention")
                edges.append(edge)

        return edges

    def _create_relation_edges(
        self,
        mesh_node_ids: Sequence[str],
        relations: Sequence[PubTatorRelation],
    ) -> list[PubTatorEdge]:
        """Only create BioREx annotated edges"""
        parser = PubTatorRelationParser(mesh_node_ids)

        edges = []
        for relation in relations:
            if (node_ids := parser.parse(relation)) is None:
                continue
            else:
                edges.append(
                    PubTatorEdge(
                        node_ids[0],
                        node_ids[1],
                        relation.pmid,
                        relation.relation_type,
                        source_id=node_ids[0],
                    )
                )

        return edges

    def _create_semantic_edges(
        self, article: PubTatorArticle, nodes: dict[str, PubTatorNode], article_num: int = 0
    ) -> list[PubTatorEdge]:
        """Create edges using LLM semantic analysis

        Args:
            article: PubTator article with title and abstract
            nodes: Dictionary mapping node IDs to PubTatorNode objects
            article_num: Current article number for progress tracking

        Returns:
            List of PubTatorEdge objects for semantically-identified relationships
        """
        if not self.semantic_extractor:
            logger.error("Semantic extractor not initialized")
            return []

        try:
            semantic_edges = self.semantic_extractor.analyze_article_relationships(
                article, nodes, article_num
            )

            # Convert SemanticEdge to PubTatorEdge
            pubtator_edges = self.semantic_extractor.convert_to_pubtator_edges(semantic_edges)

            return pubtator_edges

        except Exception as e:
            logger.error(f"Error during semantic edge creation for PMID {article.pmid}: {e}")
            return []

    def _add_nodes(self, nodes: Mapping[str, PubTatorNode]):
        # Remember skipped mentions so _add_edges does not recreate them as bare nodes.
        skipped = self.__dict__.setdefault("_skipped_node_ids", set())
        for node_id, data in nodes.items():
            # Source validation: ensure node has valid PMID
            if not hasattr(data, "pmid") or not data.pmid or str(data.pmid).strip() == "":
                logger.warning(f"Skipping invalid node {node_id}: missing or empty PMID")
                skipped.add(node_id)
                continue

            # Source validation: ensure node has required basic attributes
            if not hasattr(data, "name") or not data.name:
                logger.warning(f"Skipping invalid node {node_id}: missing name")
                skipped.add(node_id)
                continue

            # PubTator3's upstream NER occasionally annotates a bare numeric fragment (e.g. a
            # truncated identifier or dosage figure) as an entity mention. A purely numeric string
            # is never a valid biomedical entity display name, so drop it defensively here rather
            # than let it surface as a node/edge endpoint downstream.
            if data.name.strip().isdigit():
                logger.warning(
                    f"Skipping invalid node {node_id}: numeric-only name {data.name!r} "
                    "(likely an upstream NER annotation artifact)"
                )
                skipped.add(node_id)
                continue

            if not hasattr(data, "type") or not data.type:
                logger.warning(f"Skipping invalid node {node_id}: missing type")
                skipped.add(node_id)
                continue

            from netmedex.normalization import standardize_node_name

            raw_name = data.name
            # If PubTator3 tagged an Entrez Gene with a noisy synonym (e.g. 'm6A' for
            # Entrez 56339 = METTL3), prefer the official HGNC symbol when it also
            # appeared among the node's aliases (keeping 'm6A' in aliases).
            if data.type == "Gene" and data.mesh:
                hgnc_sym = canonical_gene_symbol_for_entrez(str(data.mesh).split(";")[0])
                if hgnc_sym and any(
                    str(a).strip().lower() == hgnc_sym.lower()
                    for a in (data.aliases or {data.name})
                ):
                    raw_name = hgnc_sym

            std_name, orig_acronym = standardize_node_name(raw_name, data.type, data.mesh)

            if self.graph.has_node(node_id):
                self.graph.nodes[node_id]["pmids"].add(data.pmid)
                self.graph.nodes[node_id].setdefault("name_votes", {})
                votes = self.graph.nodes[node_id]["name_votes"]
                votes[std_name] = votes.get(std_name, 0) + 1
                aliases = self.graph.nodes[node_id].setdefault("aliases", set())
                aliases.update(data.aliases or {data.name})
                if orig_acronym and orig_acronym.lower() not in {a.lower() for a in aliases}:
                    aliases.add(orig_acronym)
            else:
                mirna_arm, arm_unresolved = classify_mirna_entity_resolution(std_name)
                node_data = GraphNode(
                    _id=generate_stable_id(f"node_{node_id}"),
                    color=NODE_COLOR_MAP.get(data.type, "#888888"),
                    label_color="#000000",
                    shape=NODE_SHAPE_MAP.get(data.type, "ELLIPSE"),
                    type=data.type,
                    mesh=data.mesh,
                    name=std_name,
                    pmids={data.pmid},
                    num_articles=None,
                    weighted_num_articles=None,
                    mirna_arm=mirna_arm,
                    arm_unresolved=arm_unresolved,
                    marked=False,
                    parent=None,
                    pos=None,
                )
                self.graph.add_node(node_id, **asdict(node_data))
                self.graph.nodes[node_id]["name_votes"] = {std_name: 1}
                node_aliases = set(data.aliases or {data.name})
                if orig_acronym and orig_acronym.lower() not in {a.lower() for a in node_aliases}:
                    node_aliases.add(orig_acronym)
                self.graph.nodes[node_id]["aliases"] = node_aliases

    def _add_study_species_context(
        self, article: PubTatorArticle, nodes: Mapping[str, PubTatorNode]
    ) -> None:
        """Record PMID-level species context without changing node identity."""
        species = sorted(
            {
                (str(annotation.mesh), str(annotation.name))
                for annotation in article.annotations
                if str(annotation.type).casefold() == "species"
            }
        )
        if not species:
            return
        context = [
            {"taxon_id": taxon_id, "name": name}
            for taxon_id, name in species
        ]
        for node_id in nodes:
            if self.graph.has_node(node_id):
                self.graph.nodes[node_id].setdefault(
                    "study_species_by_pmid", {}
                )[str(article.pmid)] = context

    def _add_edges(self, edges: Sequence[PubTatorEdge]):
        skipped = getattr(self, "_skipped_node_ids", set())
        for edge in edges:
            # _add_nodes may skip an entity (e.g. numeric-only name "293"). Adding
            # its edge would let networkx create a bare node without attributes,
            # which crashes later when the same entity is mentioned normally.
            if any(
                nid in skipped and not self.graph.has_node(nid)
                for nid in (edge.node1_id, edge.node2_id)
            ):
                continue
            mechanism_event = build_mechanism_event(
                source_id=edge.source_id,
                target_id=(
                    edge.node2_id
                    if edge.source_id == edge.node1_id
                    else edge.node1_id
                ),
                pmid=edge.pmid,
                relation=edge.relation,
                evidence=edge.evidence,
                confidence=edge.confidence,
                study_type=edge.study_type,
            )
            if self.graph.has_edge(edge.node1_id, edge.node2_id):
                # Edge exists - update relations and metadata
                edge_data = self.graph.edges[edge.node1_id, edge.node2_id]
                relation_dict: dict[str, set[str]] = edge_data["relations"]

                if relation_dict.get(edge.pmid) is None:
                    relation_dict[edge.pmid] = {edge.relation}
                else:
                    relation_dict[edge.pmid].add(edge.relation)

                # Update semantic metadata if present
                if edge.confidence is not None:
                    if edge_data.get("confidences") is None:
                        edge_data["confidences"] = {}
                    if edge.pmid not in edge_data["confidences"]:
                        edge_data["confidences"][edge.pmid] = {}
                    edge_data["confidences"][edge.pmid][edge.relation] = edge.confidence

                if edge.evidence is not None:
                    if edge_data.get("evidences") is None:
                        edge_data["evidences"] = {}
                    if edge.pmid not in edge_data["evidences"]:
                        edge_data["evidences"][edge.pmid] = {}
                    edge_data["evidences"][edge.pmid][edge.relation] = edge.evidence

                if mechanism_event is not None:
                    events = edge_data.get("mechanism_events")
                    if not isinstance(events, dict):
                        events = {}
                        edge_data["mechanism_events"] = events
                    events.setdefault(edge.pmid, {})[edge.relation] = mechanism_event

                if getattr(edge, "claim", None) is not None:
                    claims = edge_data.get("claims")
                    if not isinstance(claims, dict):
                        claims = {}
                        edge_data["claims"] = claims
                    claims.setdefault(edge.pmid, []).append(edge.claim)

                # Set source_id if present in PubTatorEdge and not already set
                if edge.source_id is not None and edge_data.get("source_id") is None:
                    edge_data["source_id"] = edge.source_id
            else:
                # Create new edge with metadata
                confidences = None
                evidences = None
                mechanism_events = None
                claims = None

                if edge.confidence is not None:
                    confidences = {edge.pmid: {edge.relation: edge.confidence}}

                if edge.evidence is not None:
                    evidences = {edge.pmid: {edge.relation: edge.evidence}}

                if mechanism_event is not None:
                    mechanism_events = {
                        edge.pmid: {edge.relation: mechanism_event}
                    }

                if getattr(edge, "claim", None) is not None:
                    claims = {edge.pmid: [edge.claim]}

                edge_data = GraphEdge(
                    _id=generate_stable_id(f"edge_{edge.node1_id}_{edge.node2_id}"),
                    type="semantic" if self.edge_method == "semantic" else "node",
                    relations={edge.pmid: {edge.relation}},
                    num_relations=None,
                    weighted_num_relations=None,
                    npmi=None,
                    edge_weight=None,
                    edge_width=None,
                    confidences=confidences,
                    evidences=evidences,
                    mechanism_events=mechanism_events,
                    claims=claims,
                    source_id=edge.source_id,
                )
                self.graph.add_edge(edge.node1_id, edge.node2_id, **asdict(edge_data))

    def _add_attributes(self, article: PubTatorArticle):
        # Add pmid_title and pmid_abstract as graph attributes
        self.graph.graph["pmid_title"][article.pmid] = article.title
        if article.abstract:
            self.graph.graph["pmid_abstract"][article.pmid] = article.abstract

        # Store full bibliography metadata for RIS export
        pmid_metadata = {
            "journal": article.journal,
            "date": article.date,
            "doi": article.doi,
            "volume": article.volume,
            "issue": article.issue,
            "pages": article.pages,
            "authors": article.metadata.get("authors") if article.metadata else None,
            "citation_count": article.metadata.get("citation_count") if article.metadata else None,
            "study_category": article.metadata.get("study_category") if article.metadata else None,
            "is_review": article.metadata.get("is_review") if article.metadata else None,
        }
        self.graph.graph["pmid_metadata"][article.pmid] = pmid_metadata

    def _init_graph_attributes(self):
        self.graph.graph["pmid_title"] = {}
        self.graph.graph["pmid_abstract"] = {}  # NEW: Store abstracts for RAG
        self.graph.graph["pmid_metadata"] = {}  # NEW: Store full bibliography metadata
        self.graph.graph["graph_schema_version"] = CURRENT_GRAPH_SCHEMA_VERSION
        self.graph.graph["ner_schema_version"] = CURRENT_NER_SCHEMA_VERSION
        # Lets downstream Chat code (see ChatSession.send_message) tell whether
        # switching to Semantic Analysis would actually help a given session,
        # instead of suggesting it unconditionally whenever Layer 3 comes up thin.
        self.graph.graph["edge_method"] = self.edge_method

    def calculate_citation_weights(self) -> dict[str, float]:
        """Calculate time-normalized citation weights for articles.

        Formula: weight = log10( (citations / age) + 1.1 ) + 1.0
        Age = CurrentYear - PubYear + 1
        This gives a boost to highly cited and recent papers.
        """
        import datetime

        from netmedex.utils import calculate_citation_weight

        current_year = datetime.datetime.now().year
        weights = {}

        pmid_metadata = self.graph.graph.get("pmid_metadata", {})
        for pmid, meta in pmid_metadata.items():
            weights[pmid] = calculate_citation_weight(
                meta.get("citation_count"), meta.get("date"), current_year
            )

        return weights


def save_graph(
    G: nx.Graph,
    savepath: str | Path,
    output_filetype: Literal["xgmml", "html", "json", "pickle"],
):
    format_function_map = {
        "xgmml": "netmedex.cytoscape_xgmml.save_as_xgmml",
        "html": "netmedex.cytoscape_js.save_as_html",
        "json": "netmedex.cytoscape_js.save_as_json",
    }
    if output_filetype == "pickle":
        with open(savepath, "wb") as f:
            pickle.dump(G, f)
    else:
        module_path, func_name = format_function_map[output_filetype].rsplit(".", 1)
        module = importlib.import_module(module_path)
        save_func = getattr(module, func_name)
        save_func(G, savepath)

    logger.info(f"Save graph to {savepath}")


class _RestrictedGraphUnpickler(pickle.Unpickler):
    """Restricted unpickler for NetMedEx NetworkX graph payloads."""

    _ALLOWED = {
        "builtins": {
            "dict",
            "list",
            "tuple",
            "set",
            "frozenset",
            "str",
            "int",
            "float",
            "bool",
            "bytes",
            "bytearray",
        },
        "collections": {"defaultdict", "OrderedDict", "deque"},
        "datetime": {"timedelta", "datetime", "date", "time", "timezone"},
        "http.cookiejar": {"Cookie", "DefaultCookiePolicy"},
        "netmedex.pubtator_data": {"PubTatorAnnotation", "PubTatorArticle", "PubTatorRelation"},
        "netmedex.pubtator_graph_data": {"PubTatorEdge", "PubTatorNode"},
        "netmedex.semantic_re": {"SemanticEdge"},
        "networkx.classes.graph": {"Graph"},
        "networkx.classes.digraph": {"DiGraph"},
        "networkx.classes.multigraph": {"MultiGraph"},
        "networkx.classes.multidigraph": {"MultiDiGraph"},
        "networkx.classes.reportviews": {
            "NodeView",
            "EdgeView",
            "DegreeView",
            "NodeDataView",
            "EdgeDataView",
            "DegreeDataView",
            "AdjacencyView",
            "AtlasView",
            "DiDegreeView",
            "InDegreeView",
            "OutDegreeView",
            "InEdgeView",
            "OutEdgeView",
        },
        "networkx.classes.coreviews": {
            "AdjacencyView",
            "AtlasView",
            "FilterAdjacency",
            "FilterAtlas",
            "FilterMultiAdjacency",
            "FilterMultiInner",
            "UnionAdjacency",
            "UnionAtlas",
            "UnionMultiAdjacency",
            "UnionMultiInner",
        },
        "networkx.classes.filters": {"no_filter", "hide_nodes", "hide_edges"},
        "numpy": {"ndarray", "dtype", "int64", "int32", "float64", "float32", "bool_"},
        "numpy.core.multiarray": {"_reconstruct", "scalar", "_vec_string"},
        "numpy._core.multiarray": {"_reconstruct", "scalar", "_vec_string"},
        "numpy.core.numeric": {"_frombuffer", "_reconstruct", "scalar"},
        "numpy._core.numeric": {"_frombuffer", "_reconstruct", "scalar"},
        "numpy._core._multiarray_umath": {"_reconstruct", "scalar"},
        "requests.cookies": {"RequestsCookieJar"},
        "requests.models": {"PreparedRequest", "Response"},
        "requests.structures": {"CaseInsensitiveDict"},
        "urllib3.response": {"HTTPResponse"},
    }

    def find_class(self, module, name):
        allowed_names = self._ALLOWED.get(module, set())
        if name in allowed_names:
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"Blocked pickle class: {module}.{name}")


def safe_load_graph_pickle(payload: bytes) -> nx.Graph:
    # No fallback to plain pickle: uploaded graph files reach this function, and
    # an unrestricted load would run whatever code the file references. A graph
    # that needs another class gets it added to _RestrictedGraphUnpickler._ALLOWED.
    graph = _RestrictedGraphUnpickler(io.BytesIO(payload)).load()
    if not isinstance(graph, nx.Graph):
        raise ValueError("Graph pickle payload is not a NetworkX graph.")
    return graph


def unsafe_load_graph(graph_pickle_path: str):
    with open(graph_pickle_path, "rb") as f:
        G = pickle.load(f)

    return G


def load_graph(graph_pickle_path: str):
    with open(graph_pickle_path, "rb") as f:
        graph = safe_load_graph_pickle(f.read())
    status = graph_schema_status(graph)
    if status["rebuild_required"]:
        logger.warning(
            "Frozen graph predates the current ontology-NER schema and must be "
            "rebuilt to include BiologicalProcess, Phenotype, and Pathway nodes: %s",
            ", ".join(status["reasons"]),
        )
    return graph
