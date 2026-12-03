from __future__ import annotations

import logging
from collections import defaultdict

import networkx as nx
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

logger = logging.getLogger(__name__)

# Node types that require a much stricter threshold to prevent merging paralog genes,
# protein isoforms, and mutation variants (e.g. ALDH1A3 vs ALDH1A1, H3.1 K27M vs H3.3 K27M).
_PROTECTED_TYPES = {"Gene", "ProteinMutation", "DNAMutation", "SNP"}

# Threshold for protected types. Near-identity required (~1-2 character difference threshold).
_GENE_THRESHOLD = 0.995

# Type-constrained biomedical acronym map to expand short abbreviations into full descriptive names.
# Strictly type-gated to prevent misattribution ("張冠李戴"), e.g., 'ra' in Disease -> 'rheumatoid arthritis',
# but 'ra' in Chemical -> 'retinoic acid', while Gene/variant nodes are NEVER altered.
BIOMEDICAL_ACRONYM_MAP: dict[str, dict[str, str]] = {
    "Disease": {
        "ra": "rheumatoid arthritis",
        "oa": "osteoarthritis",
        "sle": "systemic lupus erythematosus",
        "t2dm": "type 2 diabetes mellitus",
        "t1dm": "type 1 diabetes mellitus",
        "dm": "diabetes mellitus",
        "cad": "coronary artery disease",
        "chd": "coronary heart disease",
        "ckd": "chronic kidney disease",
        "als": "amyotrophic lateral sclerosis",
        "pd": "parkinson's disease",
        "ad": "alzheimer's disease",
        "ibd": "inflammatory bowel disease",
        "uc": "ulcerative colitis",
        "cd": "crohn's disease",
        "copd": "chronic obstructive pulmonary disease",
        "ipf": "idiopathic pulmonary fibrosis",
        "nafld": "nonalcoholic fatty liver disease",
        "nash": "nonalcoholic steatohepatitis",
        "hcv": "hepatitis c virus infection",
        "hbv": "hepatitis b virus infection",
        "hiv": "human immunodeficiency virus infection",
        "ms": "multiple sclerosis",
        "ra/oa": "rheumatoid arthritis / osteoarthritis",
        "nsclc": "non-small cell lung cancer",
        "sclc": "small cell lung cancer",
        "hnscc": "head and neck squamous cell carcinoma",
        "rcc": "renal cell carcinoma",
        "hcc": "hepatocellular carcinoma",
        "gbm": "glioblastoma multiforme",
        "amd": "age-related macular degeneration",
        "ards": "acute respiratory distress syndrome",
        "dcm": "dilated cardiomyopathy",
        "hcm": "hypertrophic cardiomyopathy",
        "scd": "sickle cell disease",
        "mi": "myocardial infarction",
    },
    "Chemical": {
        "ra": "retinoic acid",
        "dha": "docosahexaenoic acid",
        "epa": "eicosapentaenoic acid",
        "naa": "n-acetylaspartate",
        "ros": "reactive oxygen species",
        "rns": "reactive nitrogen species",
        "lps": "lipopolysaccharide",
        "5-fu": "fluorouracil",
        "mtx": "methotrexate",
        "ctx": "cyclophosphamide",
        "hcq": "hydroxychloroquine",
        "ssz": "sulfasalazine",
    },
    "BiologicalProcess": {
        "emt": "epithelial-mesenchymal transition",
        "met": "mesenchymal-epithelial transition",
    },
    "Phenotype": {
        "bp": "blood pressure",
        "bmi": "body mass index",
        "hr": "heart rate",
    },
}

# High-precision MeSH CUI to preferred canonical descriptor map.
# Used to replace raw surface text mentions with official ontology descriptor names when CUI is present.
MESH_CUI_TO_PREFERRED_NAME: dict[str, str] = {
    "D001172": "rheumatoid arthritis",
    "D010003": "osteoarthritis",
    "D003924": "type 2 diabetes mellitus",
    "D003922": "type 1 diabetes mellitus",
    "D003920": "diabetes mellitus",
    "D008180": "systemic lupus erythematosus",
    "D003324": "coronary artery disease",
    "D003327": "coronary disease",
    "D051436": "chronic kidney disease",
    "D000544": "alzheimer's disease",
    "D010300": "parkinson's disease",
    "D000690": "amyotrophic lateral sclerosis",
    "D015212": "inflammatory bowel disease",
    "D003424": "crohn's disease",
    "D003093": "ulcerative colitis",
    "D029424": "chronic obstructive pulmonary disease",
    "D011561": "pulmonary fibrosis",
    "D065626": "non-alcoholic fatty liver disease",
    "D016896": "brain neoplasms",
    "D002289": "non-small-cell lung carcinoma",
    "D018288": "small cell lung carcinoma",
    "D002294": "squamous cell carcinoma",
    "D006526": "hepatitis c",
    "D006509": "hepatitis b",
    "D015658": "hiv infections",
    "D020521": "stroke",
    "D006333": "heart failure",
    "D009203": "myocardial infarction",
    "D008545": "melanoma",
}


def standardize_node_name(
    name: str, node_type: str, mesh_cui: str | None = None
) -> tuple[str, str | None]:
    """
    Standardizes a node's display name using MeSH CUI lookup and entity-type-gated acronym expansion.

    Args:
        name: Current node display name (e.g. 'ra')
        node_type: Node semantic type (e.g. 'Disease', 'Gene', 'Chemical')
        mesh_cui: Optional MeSH ID (e.g. 'D001172')

    Returns:
        tuple[str, str | None]: (standardized_name, original_acronym_if_expanded)

    Safety Rules ("張冠李戴" Protection):
        1. Protected types ('Gene', 'ProteinMutation', 'DNAMutation', 'SNP') are NEVER modified
           by acronym expansion to preserve genetic symbol specificity.
        2. MeSH CUI preferred name lookup takes precedence when CUI is matched.
        3. Acronym expansion is strictly gated by node_type.
    """
    if not name or not isinstance(name, str):
        return name, None

    # Rule 1: Never expand acronyms for protected genetic/variant node types
    if node_type in _PROTECTED_TYPES:
        return name, None

    clean_name = name.strip()
    norm_name = clean_name.lower()

    # Rule 2: CUI-based preferred name replacement
    if mesh_cui and str(mesh_cui).strip():
        cui_key = str(mesh_cui).strip()
        if cui_key in MESH_CUI_TO_PREFERRED_NAME:
            preferred = MESH_CUI_TO_PREFERRED_NAME[cui_key]
            if norm_name != preferred:
                return preferred, clean_name

    # Rule 3: Type-gated acronym expansion
    if node_type in BIOMEDICAL_ACRONYM_MAP:
        acronym_dict = BIOMEDICAL_ACRONYM_MAP[node_type]
        if norm_name in acronym_dict:
            expanded = acronym_dict[norm_name]
            return expanded, clean_name

    return clean_name, None


def apply_node_acronym_and_mesh_standardization(G: nx.Graph) -> int:
    """
    Iterates through graph nodes and applies MeSH preferred name replacement
    and type-gated acronym expansion. Updates node names in-place and adds original
    abbreviations to the node's 'aliases' set for searchability.
    """
    modified_count = 0
    for node_id, data in G.nodes(data=True):
        current_name = data.get("name", "")
        node_type = data.get("type", "")
        mesh_cui = data.get("mesh", None)

        new_name, orig_acronym = standardize_node_name(current_name, node_type, mesh_cui)
        if new_name and new_name != current_name:
            data["name"] = new_name
            aliases = data.setdefault("aliases", set())
            if isinstance(aliases, set):
                aliases.add(current_name)
            elif isinstance(aliases, list):
                data["aliases"] = set(aliases) | {current_name}
            else:
                data["aliases"] = {current_name}
            if orig_acronym:
                data["aliases"].add(orig_acronym)
            modified_count += 1
    return modified_count


_NO_ID = {"-", "none", "null", "n/a", "na"}


def _remap_edge_direction(data: dict, merging_map: dict) -> dict:
    """Edge data with its direction fields pointing at merged node ids.

    `source_id` (and each mechanism event's source / target) name the node a
    relation starts from. After a merge they would name a node that no longer
    exists, and the network drew such an edge pointing the wrong way."""
    data = dict(data)
    if data.get("source_id") is not None:
        data["source_id"] = merging_map.get(data["source_id"], data["source_id"])
    events = data.get("mechanism_events")
    if isinstance(events, dict):
        remapped = {}
        for pmid, by_rel in events.items():
            remapped[pmid] = {}
            for rel, ev in (by_rel or {}).items():
                if isinstance(ev, dict):
                    ev = dict(ev)
                    for key in ("source_id", "target_id"):
                        if ev.get(key) is not None:
                            ev[key] = merging_map.get(ev[key], ev[key])
                remapped[pmid][rel] = ev
        data["mechanism_events"] = remapped
    return data


def normalize_knowledge_graph(
    G: nx.Graph, llm_client, threshold: float = 0.96, progress_callback=None
):
    """
    Normalizes a Knowledge Graph by merging semantically similar nodes using sapBERT-style embeddings.

    Args:
        G: NetworkX Graph object
        llm_client: LLM client for fetching embeddings (must have get_embeddings method)
        threshold: Cosine similarity threshold for non-gene node merging (default 0.96)
        progress_callback: Optional callback for reporting progress (current, total, status, error)

    Returns:
        nx.Graph: The normalized graph

    Notes:
        Gene, ProteinMutation, DNAMutation, and SNP nodes always use a stricter threshold
        (_GENE_THRESHOLD = 0.995) to prevent merging paralog genes and protein isoforms.
        Cross-type merges (e.g. Disease node vs Gene node) are never performed in the
        vector-similarity pass.
    """
    if G.number_of_nodes() == 0:
        return G

    # Pre-pass: Expand acronyms and replace MeSH preferred names
    expanded_count = apply_node_acronym_and_mesh_standardization(G)
    if expanded_count > 0:
        logger.info(f"Standardized and expanded {expanded_count} acronym/MeSH node names.")

    # 1. Extract node names for embedding and initial case-pass
    logger.info("Preparing metadata for normalization...")
    node_ids = list(G.nodes())
    node_data_list = [G.nodes[node_id] for node_id in node_ids]
    display_names = [
        data.get("name", node_id) for node_id, data in zip(node_ids, node_data_list)
    ]
    node_types = [data.get("type", "unknown") for data in node_data_list]
    node_cuis = [data.get("mesh") for data in node_data_list]
    # "-" marks an entity without an identifier (PubTator's placeholder). It is
    # not a shared identifier: treated as one, the CUI pass below merged every
    # unidentified Chemical of a search into a single node (bilosome, Se
    # nanoparticles, liraglutide, cashew nut shell liquid, ... -> "3',5'-cyclic
    # adenosine monophosphate", 13 articles and 33 edges).
    node_cuis = [
        c if c and str(c).strip() and str(c).strip().lower() not in _NO_ID else None
        for c in node_cuis
    ]

    merging_map = {}

    # 1.5 Case-Insensitive Pass: Merge identical names regardless of case.
    # For protected types (Gene etc.), only merge within the same type to avoid
    # collapsing e.g. a gene and a disease that happen to share a name (e.g. SHH).
    name_to_id = defaultdict(list)
    for i, name in enumerate(display_names):
        norm_name = name.strip().lower()
        name_to_id[norm_name].append(i)

    for indices in name_to_id.values():
        if len(indices) < 2:
            continue

        # Protected biomedical identifiers are identity-bearing.  The same
        # symbol can denote different species (or paralogs), so name equality
        # is not sufficient to merge Gene/variant nodes.
        protected_in_group = [idx for idx in indices if node_types[idx] in _PROTECTED_TYPES]
        unprotected_in_group = [idx for idx in indices if node_types[idx] not in _PROTECTED_TYPES]

        # Merge protected-type duplicates only within the same subtype *and*
        # the same explicit identifier.  Missing identifiers remain separate.
        type_buckets = defaultdict(list)
        for idx in protected_in_group:
            if node_cuis[idx] is not None:
                type_buckets[(node_types[idx], node_cuis[idx])].append(idx)
        for bucket in type_buckets.values():
            if len(bucket) > 1:
                canonical_idx = bucket[0]
                for idx in bucket:
                    if node_cuis[idx]:
                        canonical_idx = idx
                        break
                canonical_nid = node_ids[canonical_idx]
                for idx in bucket:
                    if idx != canonical_idx:
                        merging_map[node_ids[idx]] = canonical_nid

        # Merge unprotected duplicates (Disease, Chemical, ENTITY, etc.) freely
        if len(unprotected_in_group) > 1:
            canonical_idx = unprotected_in_group[0]
            for idx in unprotected_in_group:
                if node_cuis[idx]:
                    canonical_idx = idx
                    break
            canonical_nid = node_ids[canonical_idx]
            for idx in unprotected_in_group:
                if idx != canonical_idx:
                    merging_map[node_ids[idx]] = canonical_nid

    # 1.6 CUI-based Pass: merge nodes that share the same non-null MeSH ID.
    # This catches abbreviation/alias pairs (e.g. "hcv" ↔ "hepatitis c virus")
    # that have identical expert CUIs but different surface names, which the
    # case-insensitive pass and embedding pass both miss.
    cui_to_indices: dict[str, list[int]] = defaultdict(list)
    for i, cui in enumerate(node_cuis):
        if cui and str(cui).strip() and node_ids[i] not in merging_map:
            cui_to_indices[str(cui).strip()].append(i)

    for cui, indices in cui_to_indices.items():
        if len(indices) < 2:
            continue
        # Group by node type to avoid cross-type merges (e.g. a Gene CUI vs Disease CUI clash)
        type_buckets: dict[str, list[int]] = defaultdict(list)
        for idx in indices:
            type_buckets[node_types[idx]].append(idx)
        for bucket in type_buckets.values():
            if len(bucket) < 2:
                continue
            # Prefer the longest (most descriptive) name as canonical
            canonical_idx = max(bucket, key=lambda idx: len(display_names[idx] or ""))
            canonical_nid = node_ids[canonical_idx]
            for idx in bucket:
                if idx != canonical_idx and node_ids[idx] not in merging_map:
                    merging_map[node_ids[idx]] = canonical_nid
                    logger.debug(
                        f"CUI merge: '{display_names[idx]}' → '{display_names[canonical_idx]}' (CUI={cui})"
                    )

    if progress_callback:
        progress_callback(1, 5, "Metadata analysis complete.", None)

    # 2. Fetch embeddings for all node display names
    total_nodes = len(node_ids)
    logger.info(f"Fetching embeddings for {total_nodes} identifiers via {llm_client.provider}...")
    if progress_callback:
        progress_callback(2, 5, f"Fetching embeddings for {total_nodes} nodes...", None)

    try:
        embeddings = llm_client.get_embeddings(display_names)
    except Exception as e:
        logger.error(f"Failed to fetch embeddings: {e}")
        if progress_callback:
            progress_callback(2, 5, "Embedding failed (skipping vector normalization)", e)
        return G

    if not embeddings or len(embeddings) != total_nodes:
        logger.warning("Embedding result count mismatch. Skipping vector normalization.")
        return G

    # 3. Compute Similarity and Find Clusters
    if progress_callback:
        progress_callback(3, 5, "Computing similarity clusters...", None)

    embeddings_array = np.array(embeddings)
    sim_matrix = cosine_similarity(embeddings_array)

    processed_indices = set()

    for i in range(len(node_ids)):
        nid = node_ids[i]
        if i in processed_indices or nid in merging_map:
            continue

        type_i = node_types[i]
        is_protected_i = type_i in _PROTECTED_TYPES
        # Use stricter threshold for protected node types
        effective_threshold = _GENE_THRESHOLD if is_protected_i else threshold

        similar_indices = np.where(sim_matrix[i] > effective_threshold)[0]

        # --- SAME-TYPE GUARD ---
        # Never merge a Gene into a Disease or vice-versa, even at high similarity.
        # Keep only candidates whose type matches node i (or is unknown).
        def _types_compatible(t1: str, t2: str) -> bool:
            if t1 == t2:
                return True
            # Allow unknown/untyped nodes to merge with anything
            if t1 == "unknown" or t2 == "unknown":
                return True
            # Protected types never merge with non-protected types
            if (t1 in _PROTECTED_TYPES) != (t2 in _PROTECTED_TYPES):
                return False
            return True

        similar_indices = np.array(
            [idx for idx in similar_indices if _types_compatible(type_i, node_types[idx])]
        )

        if is_protected_i:
            # Embedding similarity must never override a Gene/variant
            # identifier boundary.  This prevents symbols such as Mir21/PTEN
            # from collapsing across species.  An ungrounded protected node is
            # also kept separate because its identity cannot be proven.
            source_cui = node_cuis[i]
            similar_indices = np.array(
                [
                    idx
                    for idx in similar_indices
                    if node_ids[idx] not in merging_map
                    and source_cui is not None
                    and node_cuis[idx] is not None
                    and node_cuis[idx] == source_cui
                    and node_types[idx] == type_i
                ]
            )

        if len(similar_indices) > 1:
            # --- CONFLICT RESOLUTION LOGIC ---
            cui_groups = defaultdict(list)
            for idx in similar_indices:
                cui_groups[node_cuis[idx]].append(idx)

            non_null_cuis = [c for c in cui_groups.keys() if c is not None]

            if len(non_null_cuis) > 1:
                # CONFLICT: Different expert CUIs — merge only within each CUI group
                for group in cui_groups.values():
                    if len(group) > 1:
                        canonical_idx = group[0]
                        for idx in group[1:]:
                            merging_map[node_ids[idx]] = node_ids[canonical_idx]
                            processed_indices.add(idx)
            else:
                # NO CONFLICT: pick canonical by CUI presence, then index order
                if non_null_cuis:
                    canonical_cui = non_null_cuis[0]
                    canonical_idx = cui_groups[canonical_cui][0]
                else:
                    canonical_idx = i

                canonical_name_id = node_ids[canonical_idx]
                for idx in similar_indices:
                    if idx != canonical_idx:
                        merging_map[node_ids[idx]] = canonical_name_id
                        processed_indices.add(idx)

        processed_indices.add(i)

    if not merging_map:
        logger.info("No redundant nodes found. Graph is already normalized.")
        if progress_callback:
            progress_callback(5, 5, "Normalization complete (no merges needed)", None)
        return G

    # Log breakdown: case vs semantic merges
    case_merges = sum(
        1
        for src, tgt in merging_map.items()
        if display_names[node_ids.index(src)].lower() == display_names[node_ids.index(tgt)].lower()
        if src in node_ids and tgt in node_ids
    )
    merged_count = len(merging_map)
    logger.info(
        f"Merging {merged_count} redundant nodes "
        f"(case-only: ~{case_merges}, semantic: ~{merged_count - case_merges})..."
    )
    if progress_callback:
        progress_callback(4, 5, f"Merging {merged_count} redundant nodes...", None)

    # 4. Perform the Merge in NetworkX
    new_G = nx.Graph(**G.graph)

    for node, data in G.nodes(data=True):
        target = merging_map.get(node, node)
        if not new_G.has_node(target):
            new_G.add_node(target, **data)
        else:
            if data.get("pmids"):
                t_pmids = new_G.nodes[target].get("pmids")
                if t_pmids is None:
                    t_pmids = set()
                    new_G.nodes[target]["pmids"] = t_pmids
                t_pmids.update(data["pmids"])

    if progress_callback:
        progress_callback(4, 5, "Updating edge references...", None)

    for u, v, data in G.edges(data=True):
        u_new = merging_map.get(u, u)
        v_new = merging_map.get(v, v)
        data = _remap_edge_direction(data, merging_map)

        if u_new == v_new:
            continue  # Skip self-loops created by merging

        if new_G.has_edge(u_new, v_new):
            edge_entry = new_G.edges[u_new, v_new]
            rel = edge_entry.get("relations")
            if rel is None:
                rel = {}
                edge_entry["relations"] = rel
            if data.get("relations"):
                rel.update(data["relations"])

            if data.get("confidences"):
                conf = edge_entry.get("confidences")
                if conf is None:
                    conf = {}
                    edge_entry["confidences"] = conf
                conf.update(data["confidences"])
        else:
            new_G.add_edge(u_new, v_new, **data)

    logger.info(
        f"Normalization complete. Reduced node count from {total_nodes} to {new_G.number_of_nodes()}."
    )
    if progress_callback:
        progress_callback(5, 5, f"Normalization complete: {merged_count} nodes merged.", None)

    return new_G
