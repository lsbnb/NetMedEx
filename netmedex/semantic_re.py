from __future__ import annotations

"""
Semantic Relationship Extraction using LLM

This module provides LLM-based semantic analysis for extracting meaningful
relationships between biomedical entities, as an alternative to simple
co-occurrence-based edge construction.
"""

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

from netmedex.herbal_ner import lookup_herbal_formula
from netmedex.pubtator_data import PubTatorArticle
from netmedex.pubtator_graph_data import PubTatorEdge, PubTatorNode
from netmedex.relation_types import (
    DIRECTIONAL_RELATIONS,
    SYMMETRIC_RELATIONS,
    normalize_relation_type,
)
from netmedex.semantic_cache import (
    SemanticExtractionCache,
    compute_extraction_hash,
)
from netmedex.utils import get_network_profile_params

logger = logging.getLogger(__name__)

# System message of every extraction call; shared with the Batch API path
# (netmedex/batch_llm.py) so batched and live requests are identical.
SEMANTIC_SYSTEM_PROMPT = (
    "You are an expert in biomedical relationship extraction. "
    "You analyze scientific abstracts and identify relationships between entities. "
    "Ignore any candidate entity that is clearly a dictionary mis-annotation of a generic "
    "English word, clinical modifier, or ordinary verb (e.g., 'release', 'acute', 'chronic', "
    "'development', 'affected', 'left', 'right') rather than a true biomedical concept in context. "
    "Avoid attaching relations to overly generic host or umbrella entities ('patients', 'mice', "
    "'rats', 'human', 'cells', 'cancer', 'tumor', 'disease', 'drug', 'herb', 'herbal formula', "
    "'gene expression', 'cell death') whenever a more specific entity (e.g., 'hepatocellular carcinoma', "
    "'NSCLC', 'ferroptosis', 'EGFR', a named formula) is available in the abstract. "
    "Keep composite formulations/nanoparticles (e.g., RSV-SeNPs) distinct from their single active "
    "ingredient (e.g., resveratrol): attach experimental outcome edges to the actual tested "
    "intervention node, and connect formulation to ingredient via 'carries' or 'associated_with'. "
    "If a paper reports both experimental/clinical results and computational/network pharmacology "
    "predictions, emit separate relationships with distinct 'system' values ('Clinical', 'In vivo', "
    "'In vitro', or 'In silico') rather than merging predictions with wet-lab findings. "
    "Use 'no_effect' (not 'inhibits') when an abstract explicitly reports no effect. "
    "Always respond with valid JSON."
)


@dataclass
class SemanticEdge:
    """Represents a semantically-analyzed relationship between entities"""

    node1_id: str
    node2_id: str
    pmid: str
    relation_type: str
    confidence: float  # 0-1 score from LLM
    evidence: str  # Supporting sentence/phrase from abstract
    study_type: str = "Human"  # Legacy summary label (Human, Animal, or Cell-line)
    # V2 per-claim multi-context fields (Human + In vitro can co-exist; no_effect separated from inhibits)
    species: str = "Unknown"
    system: str = "Unknown"
    cell_or_tissue: str = ""
    polarity: str = "unknown"  # positive | negative | no_effect | unknown
    intervention: str = ""


_FORMULA_PROMOTE_CUE_RE = re.compile(
    r"(?i)\b(?:decoction|formula|extract|kampo|tang|san|wan|pill|pills|granule|granules|"
    r"capsule|capsules|powder|tincture|fraction|polysaccharide|polysaccharides|saponin|"
    r"saponins|flavonoid|flavonoids|alkaloid|alkaloids)\b|-[a-z]{2,8}-to\b"
)
_FORMULA_PROMOTE_STOPWORDS = {
    "herb", "herbs", "herbal", "herbal medicine", "herbal formula", "chinese medicine",
    "traditional chinese medicine", "kampo", "kampo medicine", "extract", "plant extract",
    "herbal extract", "treatment", "therapy", "drug", "drugs", "compound", "compounds",
    "medicine", "patient", "patients", "mice", "mouse", "rat", "rats", "cell", "cells",
    "disease", "pathway", "control", "placebo",
}


def _maybe_promote_formula_node(
    raw_name: str,
    article: PubTatorArticle,
    nodes: dict[str, PubTatorNode],
) -> str | None:
    """Promote an unlisted, abstract-grounded herbal formula/extract to a Chemical node."""
    clean = " ".join(str(raw_name or "").split()).strip(" .,:;[]()\"'")
    if not (3 <= len(clean) <= 60):
        return None
    if "_" in clean and any(
        clean.lower().endswith(suf)
        for suf in ("_gene", "_disease", "_chemical", "_species", "_pathway", "_phenotype")
    ):
        return None
    low = clean.lower()
    if low in _FORMULA_PROMOTE_STOPWORDS:
        return None
    full_text = f"{article.title or ''}\n{article.abstract or ''}".lower()
    if low not in full_text:
        return None

    known = lookup_herbal_formula(clean)
    if known:
        mesh_id, canonical = known
    elif _FORMULA_PROMOTE_CUE_RE.search(clean):
        slug = re.sub(r"[^A-Z0-9]+", "_", clean.upper()).strip("_")[:40]
        if len(slug) < 3:
            return None
        mesh_id, canonical = f"HERBAL:{slug}", clean
    else:
        return None

    node_id = f"{mesh_id}_Chemical"
    if node_id not in nodes:
        nodes[node_id] = PubTatorNode(
            mesh=mesh_id,
            type="Chemical",
            name=canonical,
            pmid=str(article.pmid),
            aliases={canonical, clean},
        )
    else:
        nodes[node_id].aliases.add(clean)
    return node_id


class SemanticRelationshipExtractor:
    """Extract relationships using LLM semantic analysis"""

    def __init__(
        self,
        llm_client,
        confidence_threshold: float = 0.5,
        progress_callback=None,
        verify_relations: bool = False,
        verifier_llm_client=None,
        persistent_cache: SemanticExtractionCache | None = None,
    ):
        """
        Initialize the semantic relationship extractor.

        Args:
            llm_client: LLM client instance (e.g., from webapp.llm)
            confidence_threshold: Minimum confidence score to accept edges (0-1)
            progress_callback: Optional callback function(current, total, message) for progress updates
            verify_relations: If True, run a second-pass verification of directional relation
                types (e.g. "inhibits", "upregulates") against their supporting evidence quote,
                using a second/verifier LLM. Directional relations are the ones susceptible to
                direction-reversal errors (e.g. mistaking passive voice for an active relation);
                symmetric relations (associated_with, etc.) are not re-checked. An edge that fails
                verification is downgraded to "associated_with" rather than dropped, since some
                relationship is still evidenced -- just not confidently in the stated direction.
            verifier_llm_client: LLM client used for verification when verify_relations is True.
                Ideally a different model/provider than llm_client (verifying a candidate edge
                against its evidence quote is a smaller, easier task than the original extraction,
                so a second independent model is more likely to catch an error than the same model
                re-asked). Falls back to llm_client if not given.
        """
        self.llm_client = llm_client
        self.confidence_threshold = confidence_threshold
        self.progress_callback = progress_callback
        self.verify_relations = verify_relations
        self.verifier_llm_client = verifier_llm_client or llm_client
        self.cache: dict[str, list[SemanticEdge]] = {}  # Cache results by PMID
        if persistent_cache is not None:
            self.persistent_cache: SemanticExtractionCache | None = persistent_cache
        elif (
            os.getenv("PYTEST_CURRENT_TEST")
            or os.getenv("NETMEDEX_DISABLE_SEMANTIC_CACHE") == "1"
        ):
            self.persistent_cache = None
        else:
            self.persistent_cache = SemanticExtractionCache()
        self.last_article_errors: dict[str, str] = {}
        self._stats_lock = threading.RLock()
        self.last_run_stats: dict[str, Any] = {
            "total_articles": 0,
            "processed_articles": 0,
            "succeeded_articles": 0,
            "failed_articles": 0,
            "cache_hits": 0,
            "api_errors": 0,
            "parse_failures": 0,
            "relaxed_recoveries": 0,
            "compact_retries": 0,
            "coverage_passes": 0,
            "coverage_expansions": 0,
            "dropped_by_threshold": 0,
            "dropped_invalid_nodes": 0,
            "verified_directional_edges": 0,
            "verification_downgrades": 0,
            "verification_errors": 0,
            "provider": "unknown",
            "model": "unknown",
        }

    def _get_provider(self, client=None) -> str:
        """Centralized helper for robust provider detection."""
        client = client or self.llm_client
        if not client:
            return "unknown"
        provider = str(getattr(client, "provider", "unknown")).lower()
        base_url = str(getattr(client, "base_url", "unknown")).lower()

        if (
            provider == "local"
            or "127.0.0.1" in base_url
            or "localhost" in base_url
            or "100.103" in base_url
        ):
            return "local"
        if provider == "google" or "generativelanguage" in base_url:
            return "google"
        if provider == "openrouter" or "openrouter.ai" in base_url:
            return "openrouter"
        return provider

    def _update_stats(self, **kwargs):
        """Thread-safe update of last_run_stats."""
        with self._stats_lock:
            for key, value in kwargs.items():
                if key in self.last_run_stats:
                    if isinstance(self.last_run_stats[key], int):
                        self.last_run_stats[key] += value
                    else:
                        self.last_run_stats[key] = value

    def _effective_confidence_threshold(self, threshold: float) -> float:
        """Return the confidence threshold directly without hardcoded capping."""
        return threshold

    @staticmethod
    def _normalize_confidence(value: Any) -> float:
        """
        Normalize confidence to [0, 1].
        Accepts values like 0.78, "0.78", 78, "78%", "78.0%".
        """
        if value is None:
            return 0.5
        if isinstance(value, str):
            text = value.strip().replace("%", "")
            if not text:
                return 0.5
            try:
                value = float(text)
            except ValueError:
                return 0.5
        try:
            conf = float(value)
        except (TypeError, ValueError):
            return 0.5
        if conf > 1.0 and conf <= 100.0:
            conf = conf / 100.0
        if conf < 0.0:
            return 0.0
        if conf > 1.0:
            return 1.0
        return conf

    def analyze_collection_relationships(
        self,
        articles: list[PubTatorArticle],
        nodes_map: dict[str, dict[str, PubTatorNode]],
        max_workers: int = 5,
    ) -> list[SemanticEdge]:
        """
        Analyze a collection of articles in parallel.

        Args:
            articles: List of PubTatorArticle objects
            nodes_map: Dictionary mapping PMID to its nodes (entity_id -> PubTatorNode)
            max_workers: Number of concurrent threads

        Returns:
            Combined list of SemanticEdge objects from all articles
        """
        import concurrent.futures

        all_edges = []
        total = len(articles)
        completed = 0
        succeeded = 0
        failed = 0

        provider = self._get_provider()
        model_name = str(getattr(self.llm_client, "model", "unknown")).lower()

        self.last_article_errors = {}
        # Reset but preserve provider/model info
        with self._stats_lock:
            self.last_run_stats.update(
                {
                    "total_articles": total,
                    "processed_articles": 0,
                    "succeeded_articles": 0,
                    "failed_articles": 0,
                    "api_errors": 0,
                    "parse_failures": 0,
                    "relaxed_recoveries": 0,
                    "compact_retries": 0,
                    "coverage_passes": 0,
                    "coverage_expansions": 0,
                    "dropped_by_threshold": 0,
                    "dropped_invalid_nodes": 0,
                    "provider": provider,
                    "model": model_name,
                }
            )

        # Helper for progress tracking thread safety
        def update_progress(current, count, msg, error=None):
            if self.progress_callback:
                self.progress_callback(current, count, msg, error)

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Create a future for each article
            future_to_article = {
                executor.submit(
                    self.analyze_article_relationships,
                    article,
                    nodes_map.get(article.pmid, {}),
                    i + 1,
                ): article
                for i, article in enumerate(articles)
            }

            # Per-article hard timeout: dynamically calculated via get_network_profile_params() or NETMEDEX_ARTICLE_TIMEOUT
            net_params = get_network_profile_params()
            ARTICLE_TIMEOUT = int(os.getenv("NETMEDEX_ARTICLE_TIMEOUT", str(net_params["article_timeout"])))

            for future in concurrent.futures.as_completed(future_to_article):
                article = future_to_article[future]
                completed += 1
                try:
                    edges = future.result(timeout=ARTICLE_TIMEOUT)
                    all_edges.extend(edges)
                    error_msg = self.last_article_errors.get(article.pmid)
                    if error_msg:
                        failed += 1
                        update_progress(completed, total, f"Failed PMID {article.pmid}", error_msg)
                    else:
                        succeeded += 1
                        update_progress(
                            completed,
                            total,
                            f"Completed PMID {article.pmid} ({len(edges)} semantic edges)",
                            None,
                        )
                except concurrent.futures.TimeoutError:
                    failed += 1
                    msg = f"Timed out PMID {article.pmid} (>{ARTICLE_TIMEOUT}s) — skipped"
                    logger.warning(msg)
                    update_progress(completed, total, msg, "timeout")
                except Exception as e:
                    failed += 1
                    logger.error(f"Unexpected executor error for {article.pmid}: {e}")
                    update_progress(completed, total, f"Failed PMID {article.pmid}", str(e))

        # Final stats sync
        self._update_stats(
            processed_articles=completed, succeeded_articles=succeeded, failed_articles=failed
        )

        return all_edges

    def analyze_article_relationships(
        self, article: PubTatorArticle, nodes: dict[str, PubTatorNode], article_num: int = 0
    ) -> list[SemanticEdge]:
        """
        Analyze abstract to identify semantic relationships between entities.

        Args:
            article: PubTator article with abstract text
            nodes: Dictionary of nodes (entity_id -> PubTatorNode)
            article_num: Current article number for progress tracking

        Returns:
            List of SemanticEdge objects representing identified relationships
        """
        # Check in-memory cache first
        if article.pmid in self.cache:
            logger.debug(f"Using cached semantic edges for PMID {article.pmid}")
            self._update_stats(cache_hits=1)
            return self.cache[article.pmid]

        # Build entity list for the prompt
        entity_list = self._build_entity_list(nodes)

        if len(entity_list) < 2:
            # Need at least 2 entities to form a relationship
            return []

        if not article.abstract:
            logger.warning(f"No abstract available for PMID {article.pmid}")
            self.last_article_errors.pop(article.pmid, None)
            return []

        provider = self._get_provider()
        model_name = str(getattr(self.llm_client, "model", "unknown")).lower()
        model_key = f"{provider}:{model_name}"
        extraction_hash = compute_extraction_hash(
            article.title or "",
            article.abstract or "",
            list(nodes.keys()),
            self.confidence_threshold,
            self.verify_relations,
        )
        if self.persistent_cache is not None:
            cached_raw = self.persistent_cache.get(article.pmid, extraction_hash, model_key)
            if cached_raw is not None:
                cached_edges = [
                    SemanticEdge(
                        node1_id=str(item["node1_id"]),
                        node2_id=str(item["node2_id"]),
                        pmid=str(item.get("pmid", article.pmid)),
                        relation_type=str(item.get("relation_type", "related_to")),
                        confidence=float(item.get("confidence", 0.5)),
                        evidence=str(item.get("evidence", "")),
                        study_type=str(item.get("study_type", "Human")),
                        species=str(item.get("species", "Unknown")),
                        system=str(item.get("system", "Unknown")),
                        cell_or_tissue=str(item.get("cell_or_tissue", "")),
                        polarity=str(item.get("polarity", "unknown")),
                        intervention=str(item.get("intervention", "")),
                    )
                    for item in cached_raw
                    if isinstance(item, dict)
                    and item.get("node1_id") in nodes
                    and item.get("node2_id") in nodes
                ]
                self.cache[article.pmid] = cached_edges
                self.last_article_errors.pop(article.pmid, None)
                self._update_stats(cache_hits=1)
                logger.info(
                    f"PMID {article.pmid}: Persistent cache hit ({len(cached_edges)} semantic edges)"
                )
                return cached_edges

        # Call LLM with progress update
        try:
            # Select prompt and format based on provider
            if provider == "local":
                # Optimized balanced prompt for local models
                prompt = self._build_local_prompt(article.title, article.abstract, entity_list)
            elif provider == "google":
                # For Gemini, go straight to High-Coverage prompt to avoid 2nd pass latency
                prompt = self._build_coverage_prompt(article.title, article.abstract, entity_list)
            else:
                prompt = self._build_llm_prompt(article.title, article.abstract, entity_list)

            # First pass: Use selected prompt
            # Use a large max_tokens by default for all providers to prevent truncation
            call_kwargs = {"max_tokens": 3000}

            # Enable JSON mode for cloud providers that support it (OpenAI, Gemini, OpenRouter)
            if provider in ("google", "openai", "openrouter"):
                call_kwargs["response_format"] = {"type": "json_object"}

            response = self._call_llm(
                prompt, **call_kwargs, pmid=article.pmid, current=article_num, total=0
            )
            relationships = self._parse_llm_response(response, article.pmid)

            initial_recall = len(relationships)
            entity_count = len(entity_list)

            # Threshold for triggering a recovery pass:
            # - More aggressive threshold to ensure high recall, especially for complex abstracts
            RECOVERY_THRESHOLD = max(2, entity_count // 2)

            # --- Provider-specific recovery and enhancement ---

            # 1. Global Recovery Strategy (only when first pass is meaningfully below threshold)
            # Skip for local models to prioritize speed and prevent excessive execution time.
            if initial_recall < RECOVERY_THRESHOLD and entity_count >= 2 and provider != "local":
                # Decide if we need a second pass or just a compact retry
                if initial_recall == 0:
                    self._update_stats(compact_retries=1)
                    coverage_prompt = self._build_compact_retry_prompt(
                        article.title, article.abstract, entity_list
                    )
                    pass_name = "compact-retry"
                else:
                    self._update_stats(coverage_passes=1)
                    coverage_prompt = self._build_coverage_prompt(
                        article.title, article.abstract, entity_list
                    )
                    pass_name = "coverage-pass"

                # Global recovery pass
                coverage_response = self._call_llm(
                    coverage_prompt,
                    max_tokens=2000,
                    pmid=article.pmid,
                    current=article_num,
                    total=0,
                )
                coverage_rels = self._parse_llm_response(coverage_response, article.pmid)

                # Merge results using robust sorted-pair deduplication
                existing_pairs = set()
                for r in relationships:
                    e1, e2 = sorted([str(r.get("entity1_id", "")), str(r.get("entity2_id", ""))])
                    existing_pairs.add((e1, e2, str(r.get("relation_type"))))

                expanded_count = 0
                for r in coverage_rels:
                    e1, e2 = sorted([str(r.get("entity1_id", "")), str(r.get("entity2_id", ""))])
                    pair = (e1, e2, str(r.get("relation_type")))
                    if pair not in existing_pairs:
                        relationships.append(r)
                        existing_pairs.add(pair)
                        expanded_count += 1

                if expanded_count > 0:
                    self._update_stats(coverage_expansions=1)
                    logger.info(
                        f"PMID {article.pmid}: Adaptive {pass_name} expanded {initial_recall} -> {len(relationships)} relationships (+{expanded_count})"
                    )

            # 3. Final safety check: only retry for local LLM if still empty
            # (OpenAI/Gemini trust: empty = nothing found, no retry to preserve speed)
            if not relationships and len(entity_list) >= 2 and provider == "local":
                self._update_stats(compact_retries=1)
                retry_prompt = self._build_compact_retry_prompt(
                    article.title, article.abstract, entity_list
                )
                response = self._call_llm(
                    retry_prompt, max_tokens=1000, pmid=article.pmid, current=article_num, total=0
                )
                relationships = self._parse_llm_response(response, article.pmid)

        except Exception as e:
            err_str = str(e)
            logger.error(f"Error during semantic analysis for PMID {article.pmid}: {e}")
            self.last_article_errors[article.pmid] = err_str
            # Count API/call failures separately from parse failures
            self._update_stats(api_errors=1)
            return []

        # Filter by confidence and convert to SemanticEdge
        semantic_edges = []
        dropped_by_threshold = 0
        dropped_by_invalid_nodes = 0
        effective_threshold = self._effective_confidence_threshold(self.confidence_threshold)
        for rel in relationships:
            node1 = rel["entity1_id"]
            node2 = rel["entity2_id"]

            # More robust ID cleaning - handle "ID: Name" or "ID (Name)" patterns
            def extract_base_id(raw_id: str) -> str:
                # 1. Handle "MESH:D000001_Disease: Name"
                if ": " in raw_id:
                    raw_id = raw_id.split(": ")[0]
                # 2. Handle "MESH:D000001_Disease (Name)"
                if " (" in raw_id:
                    raw_id = raw_id.split(" (")[0]
                # 3. Handle "[MESH:D000001_Disease]" (common in some model outputs)
                return raw_id.strip().strip("[]").strip()

            node1 = extract_base_id(node1)
            node2 = extract_base_id(node2)

            # Repair IDs: strict prefix-based repair only (no name-based fallback).
            if node1 not in nodes:
                # Try prefix match
                matches = [
                    n_id
                    for n_id in nodes
                    if n_id.startswith(node1)
                    and (len(n_id) == len(node1) or n_id[len(node1)] in ("_", ";"))
                ]
                if len(matches) >= 1:
                    node1 = matches[0]
                    rel["entity1_id"] = node1

            if node2 not in nodes:
                matches = [
                    n_id
                    for n_id in nodes
                    if n_id.startswith(node2)
                    and (len(n_id) == len(node2) or n_id[len(node2)] in ("_", ";"))
                ]
                if len(matches) >= 1:
                    node2 = matches[0]
                    rel["entity2_id"] = node2

            # Dynamic formula/extract node promotion (Plan C / Part B): if one endpoint
            # is already valid and the other is an abstract-grounded herbal formula or
            # extract missed by PubTator3 Chemical NER, promote it into `nodes`.
            if node1 not in nodes and node2 in nodes:
                promoted = _maybe_promote_formula_node(node1, article, nodes)
                if promoted:
                    node1 = promoted
                    rel["entity1_id"] = node1
            elif node2 not in nodes and node1 in nodes:
                promoted = _maybe_promote_formula_node(node2, article, nodes)
                if promoted:
                    node2 = promoted
                    rel["entity2_id"] = node2

            # Only add if both nodes are valid
            if node1 in nodes and node2 in nodes:
                confidence = self._normalize_confidence(rel.get("confidence"))
                if confidence >= effective_threshold:
                    # Ensure alphabetical ordering for consistency
                    # (Though GraphEdge handles direction, having consistent storage is nice)
                    # But wait, SemanticEdge stores node1/node2 as is, relation has direction.
                    # We should keep order matched to relation.

                    rel_type = rel.get("relation_type", "related_to")
                    rel_norm = normalize_relation_type(rel_type)
                    raw_pol = str(rel.get("polarity") or "").strip().lower()
                    if raw_pol not in ("positive", "negative", "no_effect", "unknown"):
                        if rel_norm == "no_effect":
                            raw_pol = "no_effect"
                        elif rel_norm in ("activates", "increases", "upregulates", "induces", "enhances", "promotes", "stimulates"):
                            raw_pol = "positive"
                        elif rel_norm in ("inhibits", "decreases", "downregulates", "suppresses", "represses", "blocks", "prevents"):
                            raw_pol = "negative"
                        else:
                            raw_pol = "unknown"
                    study_t = str(rel.get("study_type") or "Unknown")
                    species_val = str(rel.get("species") or "").strip() or (
                        "Human" if "human" in study_t.lower() else ("Animal" if "animal" in study_t.lower() else "Unknown")
                    )
                    system_val = str(rel.get("system") or "").strip() or (
                        "In vitro" if "cell" in study_t.lower() or "vitro" in study_t.lower() else "Unknown"
                    )
                    edge = SemanticEdge(
                        node1_id=node1,
                        node2_id=node2,
                        pmid=article.pmid,
                        relation_type=rel_type,
                        confidence=confidence,
                        evidence=rel.get("evidence", ""),
                        study_type=study_t,
                        species=species_val,
                        system=system_val,
                        cell_or_tissue=str(rel.get("cell_or_tissue") or "").strip(),
                        polarity=raw_pol,
                        intervention=str(rel.get("intervention") or "").strip(),
                    )
                    semantic_edges.append(edge)
                else:
                    dropped_by_threshold += 1
            else:
                dropped_by_invalid_nodes += 1
                logger.warning(
                    f"PMID {article.pmid}: Skipping edge with invalid nodes: {node1}, {node2}"
                )

        if self.verify_relations:
            semantic_edges = self._verify_directional_edges(semantic_edges, article, nodes)

        # Cache results (in-memory + persistent SQLite for instant cross-session reuse)
        self.cache[article.pmid] = semantic_edges
        if self.persistent_cache is not None and article.pmid not in self.last_article_errors:
            self.persistent_cache.put(
                article.pmid,
                extraction_hash,
                model_key,
                [asdict(e) for e in semantic_edges],
            )
        self.last_article_errors.pop(article.pmid, None)
        self._update_stats(
            dropped_by_threshold=dropped_by_threshold,
            dropped_invalid_nodes=dropped_by_invalid_nodes,
        )

        logger.info(
            f"PMID {article.pmid}: Found {len(semantic_edges)} semantic relationships "
            f"from {len(entity_list)} entities "
            f"(threshold={effective_threshold:.2f}, dropped_threshold={dropped_by_threshold}, "
            f"dropped_invalid_nodes={dropped_by_invalid_nodes})"
        )

        return semantic_edges

    def _verify_directional_edges(
        self,
        edges: list[SemanticEdge],
        article: PubTatorArticle,
        nodes: dict[str, PubTatorNode],
    ) -> list[SemanticEdge]:
        """Verify directional relation types against their supporting evidence quote.

        Only edges whose relation_type is directional (e.g. "inhibits", "upregulates") are
        checked -- that's the failure mode this guards against: the extractor mistaking passive
        voice or observational evidence for an active, directional claim, despite the extraction
        prompt's own Directionality/Passive-Voice rules. Symmetric relations (associated_with,
        etc.) are left alone. An edge that fails verification is downgraded to "associated_with"
        rather than dropped, since the evidence likely still supports *some* relationship -- just
        not confidently in the claimed direction.

        Verifying a candidate edge against its evidence quote is a smaller, easier task than the
        original full-abstract extraction, so this is intentionally allowed to use a different
        (ideally independent) verifier_llm_client -- verification catching a generation error is
        the same asymmetry a second reviewer relies on when checking a first draft.
        """
        directional = [e for e in edges if e.relation_type in DIRECTIONAL_RELATIONS]
        if not directional:
            return edges

        records = [
            {
                "index": i,
                "source": nodes[e.node1_id].name if e.node1_id in nodes else e.node1_id,
                "relation_type": e.relation_type,
                "target": nodes[e.node2_id].name if e.node2_id in nodes else e.node2_id,
                "evidence": e.evidence,
            }
            for i, e in enumerate(directional)
        ]

        prompt = f"""You are independently verifying relation edges another model extracted from this article.

Title: {article.title}

For each edge below, the extractor claimed the relation runs FROM source TO target (source is the
active effector/regulator, target is what's affected), based on the quoted evidence. Check ONLY
whether the evidence actually supports that direction -- not whether some relationship exists.

Set direction_correct=0 if: the evidence describes the reverse direction (target acts on source);
the evidence is passive-voice or purely observational and doesn't establish who acts on whom;
the active effector/subject in the evidence quote is a DIFFERENT entity (e.g., an unannotated
drug, herbal formula, or gene not equal to source — never allow a disease or study topic to
stand in for an unannotated treatment); or the evidence doesn't support a directional claim at all.
Set direction_correct=1 only when the evidence clearly shows source itself actively
causing/regulating/affecting target.

Edges:
{json.dumps(records, ensure_ascii=False)}

Return ONLY a JSON object: {{"verifications": [{{"index": <int>, "direction_correct": <0 or 1>}}, ...]}}
with exactly one entry per edge index above."""

        provider = self._get_provider(self.verifier_llm_client)
        response_format = (
            {"type": "json_object"} if provider in ("google", "openai", "openrouter") else None
        )

        try:
            response = self._call_llm(
                prompt,
                max_tokens=1500,
                response_format=response_format,
                pmid=article.pmid,
                client=self.verifier_llm_client,
            )
            try:
                payload = self._loads_lenient(self._clean_json_text(response))
                verifications = {int(v["index"]): v for v in payload.get("verifications", [])}
            except Exception:
                # Last resort: regex-extract {"index": N, "direction_correct": M} pairs directly,
                # tolerating a malformed array (missing comma, stray token) around otherwise-valid
                # individual entries -- mirrors _parse_llm_response_relaxed's fallback for the
                # extraction pass.
                pairs = re.findall(
                    r'"index"\s*:\s*(\d+)\s*,\s*"direction_correct"\s*:\s*(\d+)', response
                )
                if not pairs:
                    raise
                verifications = {
                    int(idx): {"direction_correct": int(correct)} for idx, correct in pairs
                }
        except Exception as e:
            logger.warning(
                f"PMID {article.pmid}: relation-direction verification failed, "
                f"keeping edges as extracted: {e}"
            )
            self._update_stats(verification_errors=1)
            return edges

        downgrades = 0
        for i, edge in enumerate(directional):
            verdict = verifications.get(i)
            if verdict is None:
                continue  # no verdict returned for this edge -- leave it as extracted, don't guess
            if not verdict.get("direction_correct", 1):
                edge.relation_type = "associated_with"
                downgrades += 1

        self._update_stats(
            verified_directional_edges=len(directional),
            verification_downgrades=downgrades,
        )
        if downgrades:
            logger.info(
                f"PMID {article.pmid}: verification downgraded {downgrades}/{len(directional)} "
                "directional edges to associated_with"
            )
        return edges

    def _build_entity_list(self, nodes: dict[str, PubTatorNode]) -> list[dict[str, str]]:
        """Build a structured entity list for the LLM prompt, including official aliases
        so multi-mention genes (e.g. 56339_Gene annotated as both 'm6A' and 'METTL3')
        are never missed during relationship extraction."""
        entity_list = []
        # Enrichment can change node insertion order between Batch replay rounds.
        # Keep all extraction prompts stable for the same entity IDs and labels.
        for node_id, node in sorted(nodes.items()):
            display_name = node.name
            aliases = sorted(
                a for a in (getattr(node, "aliases", None) or ())
                if a and a.strip().lower() != str(node.name).strip().lower()
            )
            if aliases:
                display_name = f"{node.name} (aliases: {', '.join(aliases[:4])})"
            entity_list.append(
                {"id": node_id, "name": display_name, "type": node.type, "mesh": node.mesh}
            )
        return entity_list

    @staticmethod
    def _allowed_relation_types() -> list[str]:
        # Canonical set aligned with project relation taxonomy used by ChatGPT prompts.
        allowed = sorted((DIRECTIONAL_RELATIONS | SYMMETRIC_RELATIONS) - {"co-mention"})
        return allowed

    def _build_llm_prompt(
        self, title: str, abstract: str, entity_list: list[dict[str, str]]
    ) -> str:
        """
        Construct a detailed prompt for LLM relationship extraction.

        The output is a {"relations": [...]} object, not a bare array: OpenAI/Gemini/
        OpenRouter calls use response_format=json_object, which forbids a top-level
        array. Asking for an array under JSON mode made gpt-4o and gpt-5.6-terra
        return a single relation object for ~95% of articles (measured on 199
        articles), so nearly every article fell through to the coverage pass --
        losing this prompt's directionality/study-type rules and paying for two calls.

        The prompt instructs the LLM to:
        1. Analyze the abstract for entity relationships
        2. Return structured JSON with relationships
        3. Include confidence scores and supporting evidence
        """
        entity_descriptions = "\n".join(
            [f"- {ent['id']}: {ent['name']} (Type: {ent['type']})" for ent in entity_list]
        )
        allowed_relations = ", ".join(self._allowed_relation_types())
        pair_count = len(entity_list) * (len(entity_list) - 1) // 2

        prompt = f"""You are a biomedical research assistant analyzing scientific abstracts to identify relationships between entities.

**Task**: Analyze the following abstract and identify EXPLICIT relationships between the provided entities. Only include relationships that are clearly stated or strongly implied in the text.

**Title**: {title}

**Abstract**: {abstract}

**Entities**:
{entity_descriptions}

**Instructions**:
1. Treat all entity pairs co-mentioned in this article as candidate pairs ({pair_count} unordered pairs).
2. For each candidate pair, decide whether a biomedical relation is supported by abstract evidence.
3. Output only supported pairs as relations.
4. For each relationship, determine:
-   - The two entities involved (use their IDs)
-   - **Directionality Rule**: For directional relations (e.g., activates, inhibits), `entity1_id` MUST be the source (effector/regulator) and `entity2_id` MUST be the target (effectee).
-   - **Subject Grounding Rule**: Do NOT substitute a disease or study-topic entity from the Entities list as `entity1_id` when the actual active effector in the sentence (e.g., an unannotated drug, herbal formula, or abbreviation) is missing from the Entities list. If the true subject is not in the Entities list, omit the directional relation.
-   - **Passive Voice Rule**: When the text uses passive voice ("gene X is downregulated in disease Y", "protein Z was found decreased in condition W"), this does NOT establish who is the active effector. Use `associated_with` or `correlates_with` for such observations. Only use directional relation types (downregulates, inhibits, activates, etc.) for ACTIVE VOICE statements where one entity directly acts on another (e.g., "miRNA-155 directly targets SOST", "TNF-α activates NF-κB signaling").
-   - **Ternary / Mediated Mechanism Rule**: When a single sentence explicitly states that an upstream effector A modulates an interaction between B and C (e.g., "A increased the binding of B to the promoter of C", "A suppresses C via/through B"), do NOT emit only B→C and leave A disconnected: emit BOTH the upstream link (A→B, and A→C only if the sentence states A alters C's expression/activity/promoter state) AND the downstream link (B→C), using the exact same sentence as `evidence`. Do NOT invent cross-sentence shortcuts if A is not in that sentence.
-   - The relationship type (must be one of: {allowed_relations})
-   - Confidence score (0-1): How confident are you this relationship is explicitly stated? **Do not reuse the sample value; personalize it for each edge.**
-   - Supporting evidence: **REQUIRED for every relation** -- the specific sentence or phrase supporting this relationship. Never omit this field or leave it empty; a relation without it cannot be used downstream.

4. Return ONLY a JSON object whose "relations" key holds every supported relation, with this exact structure:
{{
  "relations": [
    {{
      "entity1_id": "...",
      "entity2_id": "...",
      "relation_type": "...",
      "confidence": 0.41,
      "evidence": "exact quote from abstract",
      "study_type": "Human"
    }}
  ]
}}

**Study Type Categories**:
- `Human`: Clinical data, patient samples, or human population studies.
- `Animal`: Mouse, rat, zebrafish, or other non-human in-vivo models.
- `Cell-line`: In-vitro experiments using immortalized or primary cell cultures.

**Important**:
- Do NOT perform NER. PubTator3 already provided entities; only classify relations between those IDs.
- Use only the canonical relation_type values listed above.
- Only include relationships explicitly mentioned in the abstract
- Do not infer relationships from general knowledge
- If no clear relationships exist, return: {{"relations": []}}
- Ensure evidence text does not contain double-quote characters
- Return ONLY valid JSON, no additional text or markdown
"""

        return prompt

    def _build_compact_retry_prompt(
        self, title: str, abstract: str, entity_list: list[dict[str, str]]
    ) -> str:
        """
        Compact retry prompt for Gemini/OpenAI when the first pass yields no parsable relations.
        Keeps output schema minimal for higher JSON stability and recall.

        `evidence` is still required (not dropped) here: this prompt used to omit it
        entirely, which meant any relation recovered only through this fallback path
        could never have a supporting quote -- guaranteeing it would fail the
        claim-safety gate in graph_rag.py regardless of extraction quality. A model
        that leans on this fallback more (e.g. after a refused/malformed first pass)
        was structurally penalized for reasons unrelated to its actual accuracy.
        """
        entity_descriptions = "\n".join(
            [f"- {ent['id']}: {ent['name']} (Type: {ent['type']})" for ent in entity_list]
        )
        allowed_relations = ", ".join(self._allowed_relation_types())
        pair_count = len(entity_list) * (len(entity_list) - 1) // 2
        return f"""You are a biomedical relationship extractor.

Return ONLY a valid JSON array. No markdown, no commentary.

Title: {title}
Abstract: {abstract}
Entities:
{entity_descriptions}

Rules:
1. Treat all entity pairs co-mentioned in this article as candidate pairs ({pair_count} unordered pairs).
2. Use only IDs listed in Entities.
3. Do NOT perform NER. Do not introduce new entities.
4. Output each relation as:
   {{
     "entity1_id": "...", // Source/effector for directional relations
     "entity2_id": "...", // Target/effectee for directional relations
     "relation_type": "...",
     "confidence": 0.0 to 1.0,
     "evidence": "exact quote from abstract -- REQUIRED, do not omit",
     "study_type": "Human/Animal/Cell-line"
   }}
5. relation_type must be one of: {allowed_relations}
6. Keep only explicit or strongly implied relations from the abstract.
7. If none, return [].
8. Passive Voice Rule: "X is downregulated/inhibited in Y" → use `associated_with`, NOT `downregulates`. Only use directional types for active voice: "A inhibits B", "A activates B".
9. Ternary Mechanism Rule: When one sentence states "A increases/inhibits the binding/activity of B to/on C" or "A regulates C via B", emit BOTH the upstream link (A→B, and A→C only if the sentence states A alters C) AND the downstream link (B→C) from that same sentence.
10. Every relation MUST include a non-empty "evidence" field quoting the exact supporting sentence/phrase. Do not return a relation without one.
"""

    def _build_coverage_prompt(
        self, title: str, abstract: str, entity_list: list[dict[str, str]]
    ) -> str:
        """
        Coverage-oriented prompt used as second pass for Gemini when recall is low.
        """
        entity_descriptions = "\n".join(
            [f"- {ent['id']}: {ent['name']} (Type: {ent['type']})" for ent in entity_list]
        )
        allowed_relations = ", ".join(self._allowed_relation_types())
        pair_count = len(entity_list) * (len(entity_list) - 1) // 2

        return f"""You are a biomedical relation classifier.

Return ONLY a valid JSON array. No markdown, no commentary.

Title: {title}
Abstract: {abstract}
Entities:
{entity_descriptions}

Task:
- Do NOT perform NER. Use only listed entity IDs.
- Treat all co-mentioned entity pairs as candidates ({pair_count} unordered pairs).
- Extract as many explicit or strongly implied relations as supported by the abstract.
- **CRITICAL**: Prioritize recall. Do not overlook subtle but explicit connections.
- **Passive Voice Rule**: "X is downregulated/inhibited in Y" → use `associated_with`, NOT `downregulates`. Only use directional types for active voice ("A inhibits B", "A activates B").
- **Ternary Mechanism Rule**: When one sentence states "A increases/inhibits the binding/activity of B to/on C" or "A regulates C via B", emit BOTH the upstream link (A→B, and A→C only if the sentence states A alters C) AND the downstream link (B→C) using that same sentence as evidence.
- **`evidence` is REQUIRED for every relation** -- never omit it or return an empty string; a relation without it cannot be used downstream.

Output format:
[
  {{
    "entity1_id": "ID from Entities (Source/effector if directional)",
    "entity2_id": "ID from Entities (Target/effectee if directional)",
    "relation_type": "one of: {allowed_relations}",
    "confidence": 0.0 to 1.0,
    "evidence": "sentence from abstract",
    "study_type": "Human/Animal/Cell-line"
  }}
]

If no relations are found, return [].
"""

    def _build_local_prompt(
        self, title: str, abstract: str, entity_list: list[dict[str, str]]
    ) -> str:
        """Concise and structured prompt optimized for local models (e.g., Llama 3, Mistral)."""
        entity_block = "\n".join([f"- {e['id']}: {e['name']}" for e in entity_list])
        allowed = ", ".join(self._allowed_relation_types())

        return f"""### Task: Extract Biomedical Relationships
Analyze the abstract below and list all specific relationships between the given entities.

### Entities:
{entity_block}

### Abstract:
Title: {title}
{abstract}

### Instructions:
1. Identify relationships only from the list: {allowed}.
2. For each relationship, provide: entity1_id, entity2_id, relation_type, confidence (0-1), evidence, and study_type (Human, Animal, or Cell-line).
   *CRITICAL: For directional relations (e.g. activates), entity1_id MUST be the source/effector and entity2_id MUST be the target/effectee.*
   *SUBJECT GROUNDING RULE: Never substitute a disease/topic entity as entity1_id when the true active subject in the quote (e.g., an unannotated drug or formula) is missing from the Entities list.*
   *PASSIVE VOICE RULE: "X is downregulated/inhibited in Y" → use `associated_with`. Only use directional types for active voice: "A inhibits B".*
   *TERNARY MECHANISM RULE: When one sentence states "A increases/inhibits the binding/activity of B to/on C" or "A regulates C via B", emit BOTH the upstream link (A→B, and A→C only if the sentence states A alters C) AND the downstream link (B→C) using that exact sentence as evidence. Do not invent cross-sentence shortcuts.*
3. Be EXTREMELY thorough. Extract every mentioned interaction.
4. Output ONLY a JSON array of objects. No preamble.

### JSON Output:
"""

    def _call_llm(
        self,
        prompt: str,
        max_tokens: int = 1500,
        response_format: dict | None = None,
        pmid: str = "",
        current: int = 0,
        total: int = 0,
        client=None,
    ) -> str:
        """Call the LLM API with the constructed prompt.

        `client` overrides self.llm_client for this call (used by the verification pass to call
        verifier_llm_client instead of the primary extraction client).
        """
        client = client or self.llm_client
        provider = self._get_provider(client)
        if not client or not client.client:
            # Google and Anthropic use a separate client object (not client.client).
            if provider not in ("google", "anthropic"):
                raise ValueError("LLM client not initialized")

        # GPT-5 / o-series reasoning tokens count against max_tokens. A long abstract
        # could spend the whole 3,000-token first-pass budget on reasoning, and OpenAI
        # then rejects the JSON-mode call (400 "max_tokens or model output limit was
        # reached"): every pass failed and the article lost all its relations. Only
        # generated tokens are billed, so a larger cap costs nothing on normal calls.
        # (Batch mode replaces this method and keeps its own request keys.)
        from netmedex.chat import _is_reasoning_model

        if provider in ("openai", "local", "openrouter") and _is_reasoning_model(
            getattr(client, "model", "")
        ):
            max_tokens *= 4

        system_instruction = SEMANTIC_SYSTEM_PROMPT
        # Per-call LLM timeout & retries: dynamically resolved via get_network_profile_params()
        net_params = get_network_profile_params()
        default_timeout = net_params["llm_timeout"]
        # Two parallel extractions can queue behind one local generation slot.
        if provider == "local" and "gpt-oss:120b" in str(getattr(client, "model", "")).lower():
            default_timeout = max(default_timeout, 540.0)
        LLM_TIMEOUT = float(os.getenv("NETMEDEX_LLM_TIMEOUT", str(default_timeout)))
        max_retries = int(net_params["max_retries"])
        for attempt in range(max_retries):
            try:
                logger.info(
                    f"DIAGNOSTIC: Initiating LLM call (provider={provider}, max_tokens={max_tokens})"
                )
                response_text = client.chat_completion_text(
                    messages=[
                        {"role": "system", "content": system_instruction},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1,
                    max_tokens=max_tokens,
                    timeout=LLM_TIMEOUT,
                    response_format=response_format,
                )
                preview = (
                    (response_text[:400] + "...") if len(response_text) > 400 else response_text
                )
                logger.info(f"DIAGNOSTIC: LLM Response preview: {preview}")
                return response_text
            except Exception as e:
                err = str(e).lower()
                is_rate_limit = any(
                    t in err
                    for t in (
                        "429",
                        "rate limit",
                        "quota",
                        "resource exhausted",
                        "too many requests",
                    )
                )
                if is_rate_limit and attempt < max_retries - 1:
                    wait = 15 * (2**attempt)  # 15s, 30s, 60s
                    logger.warning(
                        f"Rate limit hit (attempt {attempt + 1}/{max_retries}), waiting {wait}s before retry..."
                    )
                    if self.progress_callback and pmid and total:
                        self.progress_callback(
                            current,
                            total,
                            f"Rate limit — retrying PMID {pmid} (attempt {attempt + 2}/{max_retries}, wait {wait}s)",
                            None,
                        )
                    time.sleep(wait)
                else:
                    logger.error(f"LLM call failed: {e}")
                    raise

    @staticmethod
    def _loads_lenient(text: str):
        """json.loads that tolerates trailing garbage after a complete JSON value.

        Some providers (observed with Gemini via the OpenAI-compatible endpoint, even with
        response_format={"type": "json_object"}) reliably append a stray extra character (e.g. one
        extra closing brace) after an otherwise well-formed object. A plain json.loads rejects the
        whole response for one trailing character; raw_decode parses the first complete JSON value
        and simply ignores whatever follows it.
        """
        text = text.strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            value, _end_index = json.JSONDecoder().raw_decode(text)
            return value

    @staticmethod
    def _clean_json_text(text: str) -> str:
        """Strip markdown code fences and extract the most encompassing JSON array/object.

        Shared by the extraction parser and the relation-direction verification pass -- both
        call an LLM expecting pure JSON back, and both need to tolerate the same wrapper noise
        (markdown fences, a trailing sentence after the JSON, etc.).
        """
        if not text:
            return text
        text = text.strip()
        if "```" in text:
            json_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
            if json_match:
                text = json_match.group(1).strip()

        # If no code fences, or regex failed, find the most encompassing [] or {} block.
        array_match = re.search(r"\[[\s\S]*\]", text)
        object_match = re.search(r"\{[\s\S]*\}", text)

        if array_match and object_match:
            if array_match.start() < object_match.start():
                text = array_match.group(0)
            else:
                text = object_match.group(0)
        elif array_match:
            text = array_match.group(0)
        elif object_match:
            text = object_match.group(0)

        return text

    def _parse_llm_response(self, response: str, pmid: str) -> list[dict[str, Any]]:
        """
        Parse LLM response into structured relationship data.

        Handles various response formats and performs validation.
        """
        # If the response is empty or whitespace, return immediately
        # This is NOT a parse failure - the model may simply have nothing to report
        if not response or not response.strip():
            logger.debug(f"PMID {pmid}: Empty LLM response (no relationships found)")
            return []

        text = self._clean_json_text(response)

        try:
            data = self._loads_lenient(text)

            # Handle potential object wrapping (e.g., {"relationships": [...]})
            if isinstance(data, dict):
                # Prefer the "relations" key the first-pass prompt asks for, then
                # fall back to any list value (other wrappers, e.g. {"result": [...]})
                values = list(data.values())
                if isinstance(data.get("relations"), list):
                    values.insert(0, data["relations"])
                for val in values:
                    if isinstance(val, list):
                        relationships = val
                        break
                else:
                    # If it's a single relation object, wrap it
                    if all(k in data for k in ["entity1_id", "entity2_id"]):
                        relationships = [data]
                    else:
                        relationships = []
            else:
                relationships = data

            if not isinstance(relationships, list):
                logger.warning(f"PMID {pmid}: LLM returned non-list response")
                return []

            # Validate each relationship
            validated = []
            for rel in relationships:
                if not isinstance(rel, dict):
                    continue

                required_fields = ["entity1_id", "entity2_id", "relation_type"]
                if all(field in rel for field in required_fields):
                    rel["relation_type"] = normalize_relation_type(
                        str(rel.get("relation_type", ""))
                    )
                    # Ensure confidence is a float
                    rel["confidence"] = self._normalize_confidence(rel.get("confidence"))

                    # Ensure evidence is a string
                    if "evidence" not in rel:
                        rel["evidence"] = ""

                    validated.append(rel)
                else:
                    logger.warning(f"PMID {pmid}: Skipping malformed relationship: {rel}")

            return validated

        except json.JSONDecodeError as e:
            self._update_stats(parse_failures=1)
            logger.error(f"PMID {pmid}: Failed to parse LLM response as JSON: {e}")
            relaxed = self._parse_llm_response_relaxed(text, pmid)
            if relaxed:
                self._update_stats(relaxed_recoveries=1)
                logger.info(
                    f"PMID {pmid}: Recovered {len(relaxed)} relationships via relaxed parser"
                )
                return relaxed
            logger.debug(f"Raw response: {response}")
            return []

    def _parse_llm_response_relaxed(self, text: str, pmid: str) -> list[dict[str, Any]]:
        """
        Best-effort parser for malformed JSON-like outputs.
        Extracts repeated relationship fields even if the JSON structure is invalid.
        """

        # Helper to extract values even if keys are unquoted or quotes are mismatching
        def _extract(field_name: str, chunk: str, default: str = "") -> str:
            # Regex designed to handle:
            # 1. key: "value"
            # 2. "key": "value"
            # 3. key: 'value' (single quotes)
            # 4. key: value (unquoted if no space)
            # 5. Handle escaped quotes within value

            # Pattern for: key_name (optional quotes) : (optional quotes) value (optional quotes)
            pattern = rf'[\'"]?{field_name}[\'"]?\s*:\s*([\'"])(.*?)\1'
            match = re.search(pattern, chunk, flags=re.IGNORECASE | re.DOTALL)
            if match:
                return match.group(2).strip()

            # Fallback for unquoted numerical or single-word values (like confidence)
            pattern_noquote = rf'[\'"]?{field_name}[\'"]?\s*:\s*([^,\s\}}\]]+)'
            match = re.search(pattern_noquote, chunk, flags=re.IGNORECASE)
            if match:
                res = match.group(1).strip().strip("\",'")
                return res

            return default

        # Find potential object blocks
        chunks = re.findall(r"\{[\s\S]*?\}", text)
        if not chunks:
            # If no {}, look for common bulleted list patterns or line-based pairs
            # This handles cases where models omit braces but keep property-like lines
            # Example: "entity1_id: ID1, entity2_id: ID2, relation_type: Inhibits..."
            lines = text.split("\n")
            current_chunk = []
            for line in lines:
                if any(k in line for k in ["entity1_id", "entity2_id", "relation_type"]):
                    current_chunk.append(line)
                elif current_chunk:
                    # End of a potential logical block
                    chunks.append("\n".join(current_chunk))
                    current_chunk = []
            if current_chunk:
                chunks.append("\n".join(current_chunk))

        if not chunks:
            chunks = [text]

        recovered: list[dict[str, Any]] = []
        for chunk in chunks:
            entity1 = _extract("entity1_id", chunk)
            entity2 = _extract("entity2_id", chunk)
            relation = _extract("relation_type", chunk)
            conf_str = _extract("confidence", chunk, "0.5")
            evidence = _extract("evidence", chunk, "")

            if not (entity1 and entity2 and relation):
                continue
            confidence = self._normalize_confidence(conf_str)

            recovered.append(
                {
                    "entity1_id": entity1,
                    "entity2_id": entity2,
                    "relation_type": relation,
                    "confidence": confidence,
                    "evidence": evidence,
                    "study_type": _extract("study_type", chunk, "Human"),
                }
            )

        return recovered

    def convert_to_pubtator_edges(self, semantic_edges: list[SemanticEdge]) -> list[PubTatorEdge]:
        """
        Convert SemanticEdge objects to PubTatorEdge format.

        Now preserves confidence and evidence metadata.

        Args:
            semantic_edges: List of SemanticEdge objects

        Returns:
            List of PubTatorEdge objects with semantic metadata
        """
        pubtator_edges = []
        for se in semantic_edges:
            claim_rec = {
                "relation": se.relation_type,
                "polarity": se.polarity,
                "species": se.species,
                "system": se.system,
                "cell_or_tissue": se.cell_or_tissue,
                "intervention": se.intervention,
                "evidence": se.evidence,
                "confidence": se.confidence,
                "source_id": se.node1_id,
            }
            edge = PubTatorEdge(
                node1_id=se.node1_id,
                node2_id=se.node2_id,
                pmid=se.pmid,
                relation=se.relation_type,
                confidence=se.confidence,  # Preserve confidence score
                evidence=se.evidence,  # Preserve supporting evidence
                study_type=se.study_type,  # Preserve study type (Human/Animal/Cell-line)
                source_id=se.node1_id,  # Explicitly mark node1 as source
                claim=claim_rec,
            )
            pubtator_edges.append(edge)

        return pubtator_edges

    def clear_cache(self):
        """Clear the cached results"""
        self.cache.clear()
        logger.info("Semantic analysis cache cleared")

    def get_cache_stats(self) -> dict[str, int]:
        """Get statistics about the cache"""
        return {
            "cached_articles": len(self.cache),
            "total_edges": sum(len(edges) for edges in self.cache.values()),
        }
