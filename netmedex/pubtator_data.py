from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Any

from netmedex.headers import (
    PUBTATOR_QUERY_HEADER,
    QUERY_HEADER,
    USE_MESH_VOCABULARY,
    make_kv_header,
)
from netmedex.stemmers import s_stemmer

HEADER_SYMBOL = "##"
MUTATION_PATTERNS = {
    "tmvar": re.compile(r"(tmVar:[^;]+)"),
    "hgvs": re.compile(r"(HGVS:[^;]+)"),
    "rs": re.compile(r"(RS#:[^;]+)"),
    "variantgroup": re.compile(r"(VariantGroup:[^;]+)"),
    "gene": re.compile(r"(CorrespondingGene:[^;]+)"),
    "species": re.compile(r"(CorrespondingSpecies:[^;]+)"),
    "ca": re.compile(r"(CA#:[^;]+)"),
}

ANNOTATION_TYPES = {
    "Chemical",
    "Gene",
    "Species",
    "Disease",
    "DNAMutation",
    "ProteinMutation",
    "CellLine",
    "SNP",
    "BiologicalProcess",  # GO biological_process matches, see netmedex/phenotype_ner.py
    "Phenotype",  # HPO phenotype matches, see netmedex/phenotype_ner.py
    "Pathway",  # KEGG/Reactome named-pathway matches, see netmedex/pathway_ner.py
    "CellularComponent",  # GO cellular_component matches, see netmedex/organelle_ner.py
}

logger = logging.getLogger(__name__)


_MIRNA_SURFACE_CANON_RE = re.compile(
    r"^(?:(hsa|mmu|rno|ptr|pre|pri)[-\s]+)?(?:microrna|mirna|mir)[-\s]?(\d+[a-z]?(?:-[35]p)?)$",
    re.IGNORECASE,
)


def canonicalize_mirna_surface(name: str) -> str:
    """Canonicalize surface synonyms (microRNA-134 / miRNA-134 / miR-134 -> mir-134)
    while strictly preserving species prefixes (hsa-/mmu-/rno-), precursor prefixes
    (pre-/pri-), and mature arm suffixes (-5p/-3p) so distinct biological entities
    are never merged."""
    m = _MIRNA_SURFACE_CANON_RE.match(name.strip())
    if not m:
        return name
    prefix = f"{m.group(1).lower()}-" if m.group(1) else ""
    stem = m.group(2).lower()
    return f"{prefix}mir-{stem}"


@dataclass
class PubTatorAnnotation:
    pmid: str
    start: int
    end: int
    name: str
    identifier_name: str | None
    type: str
    mesh: str  # TODO: better name for this should be 'identifier' rather than 'mesh' since not all IDs are MeSH terms

    def get_standardized_name(self) -> str:
        base = s_stemmer(self.name.strip().lower())
        return canonicalize_mirna_surface(base)

    def get_non_mesh_node_id(self, standardized_name: str) -> str:
        """Generate the node ID for a non-MeSH term"""
        # Use lowercase suffix to avoid collisions with mesh IDs (rarely, but sometimes happens)
        return f"{standardized_name}_{self.type.lower()}"

    @staticmethod
    def get_name_from_non_mesh_node_id(node_id: str) -> str:
        return node_id.split("_")[0]

    def get_mesh_node_id(self) -> list[str]:
        """Generate the node ID for a MeSH term

        Genes can have multiple MeSH terms, so always return a list.
        We view genes with mulitple MeSH terms as having multiple identities.
        """
        if self.type == "Gene":
            mesh_list = [f"{mesh}_{self.type}" for mesh in self.mesh.split(";")]
        else:
            mesh_list = [f"{self.mesh}_{self.type}"]

        return mesh_list

    @staticmethod
    def get_mesh_from_mesh_node_id(node_id: str) -> str:
        return node_id.split("_")[0]


@dataclass
class PubTatorRelation:
    pmid: str
    relation_type: str
    mesh1: str
    name1: str | None
    mesh2: str
    name2: str | None


class PubTatorLine:
    @staticmethod
    def parse(line: str) -> PubTatorAnnotation | PubTatorRelation | None:
        instance = None
        data = line.strip("\n").split("\t")
        if len(data) == 6:
            instance = PubTatorAnnotation(
                pmid=data[0].strip(),
                start=int(data[1]),
                end=int(data[2]),
                name=data[3].strip(),
                identifier_name=None,
                type=data[4].strip(),
                mesh=data[5].strip(),
            )
        elif len(data) == 4:
            instance = PubTatorRelation(
                pmid=data[0].strip(),
                relation_type=data[1].strip(),
                mesh1=data[2].strip(),
                name1=None,
                mesh2=data[3].strip().split(";")[0],
                name2=None,
            )
        return instance


@dataclass
class PubTatorArticle:
    pmid: str
    date: str | None
    journal: str | None
    doi: str | None
    title: str
    abstract: str | None
    annotations: list[PubTatorAnnotation]
    relations: list[PubTatorRelation]
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    identifiers: dict[str, str | None] | None = None
    metadata: dict[str, str] | None = None

    def to_pubtator_str(
        self,
        annotation_use_identifier_name: bool = True,
        relation_use_identifier: bool = True,
    ):
        title_str = f"{self.pmid}|t|{self.title}\n"
        abstract_str = f"{self.pmid}|a|{self.abstract}\n"

        def annotation_display_name(annotation: PubTatorAnnotation) -> str:
            if annotation_use_identifier_name:
                return annotation.identifier_name or annotation.name
            return annotation.name

        annotation_str = [
            (
                f"{self.pmid}\t"
                f"{annotation.start}\t"
                f"{annotation.end}\t"
                f"{annotation_display_name(annotation)}\t"
                f"{annotation.type}\t"
                f"{annotation.mesh}"
            )
            for annotation in self.annotations
        ]
        relation_str = [
            (
                f"{self.pmid}\t"
                f"{relation.relation_type}\t"
                f"{relation.mesh1 if relation_use_identifier else relation.name1}\t"
                f"{relation.mesh2 if relation_use_identifier else relation.name2}"
            )
            for relation in self.relations
        ]

        pubtator_str = title_str + abstract_str
        if len(annotation_str) > 0:
            pubtator_str += "\n".join(annotation_str) + "\n"
        if len(relation_str) > 0:
            pubtator_str += "\n".join(relation_str) + "\n"

        return pubtator_str


@dataclass
class PubTatorCollection:
    headers: list[str]
    articles: list[PubTatorArticle]
    metadata: dict[str, Any] = field(default_factory=dict)
    raw_biocjson: dict | None = field(default=None, repr=False)
    num_articles: int = field(init=False)

    def __post_init__(self):
        self.num_articles = len(self.articles)

    def __repr__(self) -> str:
        return f"PubTatorCollection(num_articles={self.num_articles})"

    def to_pubtator_str(
        self,
        annotation_use_identifier_name: bool = True,
        relation_use_identifier: bool = True,
        query: str | None = None,
        pubtator_query: str | None = None,
    ) -> str:
        """``query`` / ``pubtator_query`` (the user's question and the query sent
        to PubTator3) are written as ``##QUERY:`` / ``##PUBTATOR-QUERY:`` headers."""
        headers = []
        if annotation_use_identifier_name:
            headers.append(USE_MESH_VOCABULARY)
        if query:
            headers.append(make_kv_header(QUERY_HEADER, query))
        if pubtator_query:
            headers.append(make_kv_header(PUBTATOR_QUERY_HEADER, pubtator_query))

        pubtator_str = ""
        if len(headers) > 0:
            pubtator_str += "\n".join([HEADER_SYMBOL + header for header in headers]) + "\n"
        pubtator_str += "\n".join(
            article.to_pubtator_str(annotation_use_identifier_name, relation_use_identifier)
            for article in self.articles
        )

        return pubtator_str

    def to_json(self):
        return asdict(self)

    @classmethod
    def from_json(cls, collection_json: dict[str, Any]) -> PubTatorCollection:
        collection_copy = deepcopy(collection_json)

        # Post initialization handles this
        del collection_copy["num_articles"]

        parsed_articles = []
        for article_dict in collection_copy["articles"]:
            annotations = [PubTatorAnnotation(**a) for a in article_dict.get("annotations", [])]
            relations = [PubTatorRelation(**r) for r in article_dict.get("relations", [])]
            article = PubTatorArticle(
                **{k: v for k, v in article_dict.items() if k not in ("annotations", "relations")},
                annotations=annotations,
                relations=relations,
            )
            parsed_articles.append(article)

        collection_copy["articles"] = parsed_articles

        return cls(**collection_copy)


class PubTatorRelationParser:
    _mesh_node_id_mapping: dict[str, str]
    """{mesh: node_id} mapping for non-mutation terms"""
    _mutation_mesh_node_info: dict[str, dict[str, str | None]]
    """{node_id: mutation_info} for parsing mutation terms"""

    def __init__(self, mesh_node_ids: Sequence[str]) -> None:
        self._mesh_node_id_mapping = {}
        self._mutation_mesh_node_info = {}

        for mesh_node_id in mesh_node_ids:
            if len(mesh_node_id.split(";", 1)) == 1:
                self._mesh_node_id_mapping[
                    PubTatorAnnotation.get_mesh_from_mesh_node_id(mesh_node_id)
                ] = mesh_node_id
            else:
                # Likely a mutation term
                self._mutation_mesh_node_info[mesh_node_id] = self._get_mutation_info(
                    PubTatorAnnotation.get_mesh_from_mesh_node_id(mesh_node_id)
                )

    @staticmethod
    def _get_mutation_info(mesh: str) -> dict[str, str | None]:
        mutation_info = {}
        for name, pattern in MUTATION_PATTERNS.items():
            if (matched := pattern.search(mesh)) is not None:
                mutation_info[name] = matched.group(1)
            else:
                mutation_info[name] = None

        return mutation_info

    def parse(self, relation: PubTatorRelation) -> tuple[str, str] | None:
        """Parse a relation and return the node IDs of the two nodes"""
        nodes = []
        for mesh in (relation.mesh1, relation.mesh2):
            node = self._mesh_node_id_mapping.get(mesh, self.match_mutation_mesh(mesh))
            if node is None:
                logger.warning(f"Mutation not found: {mesh} (PMID: {relation.pmid})")
                return
            nodes.append(node)

        return tuple(nodes)

    def match_mutation_mesh(self, mesh: str) -> str | None:
        matched_node_id = None
        mutation_info = self._get_mutation_info(mesh)
        for node_id, info_to_match in self._mutation_mesh_node_info.items():
            is_matched = True
            for attr, value in mutation_info.items():
                if value is None:
                    continue
                if info_to_match[attr] != value:
                    is_matched = False
                    break
            if is_matched:
                matched_node_id = node_id
                break

        return matched_node_id


def load_from_collection_json(collection_json: dict[str, Any]) -> PubTatorCollection:
    return PubTatorCollection.from_json(collection_json)
