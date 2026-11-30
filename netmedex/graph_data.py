from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

NODE_COLOR_MAP = {
    "Chemical": "#67A9CF",
    "Gene": "#74C476",
    "Species": "#FD8D3C",
    "Disease": "#8C96C6",
    "DNAMutation": "#FCCDE5",
    "ProteinMutation": "#FA9FB5",
    "CellLine": "#BDBDBD",
    "SNP": "#FFFFB3",
    "BiologicalProcess": "#E6AB02",
    "Phenotype": "#B15928",
    "Pathway": "#1B9E77",
    "CellularComponent": "#80B1D3",
}
NODE_SHAPE_MAP = {
    "Chemical": "ELLIPSE",
    "Gene": "TRIANGLE",
    "Species": "DIAMOND",
    "Disease": "ROUNDRECTANGLE",
    "DNAMutation": "PARALLELOGRAM",
    "ProteinMutation": "HEXAGON",
    "CellLine": "VEE",
    "SNP": "OCTAGON",
    "BiologicalProcess": "ROUNDRECTANGLE",
    "Phenotype": "ROUNDRECTANGLE",
    "Pathway": "PENTAGON",
    "CellularComponent": "HEXAGON",
}


@dataclass
class GraphNode:
    _id: str
    color: str
    label_color: str
    shape: str
    type: str
    mesh: str
    name: str
    pmids: set[str]
    num_articles: int | None = None
    weighted_num_articles: float | None = None
    marked: bool = False
    parent: str | None = None
    pos: Sequence[float] | None = None
    mirna_arm: str | None = None  # "5p", "3p", "precursor", or None
    arm_unresolved: bool = False  # True when abstract wrote generic miR-21 without 5p/3p


@dataclass
class GraphEdge:
    _id: str
    relations: dict[str, set[str]]
    type: str
    num_relations: int | None = None
    weighted_num_relations: float | None = None
    npmi: float | None = None
    edge_weight: float | None = None
    edge_width: float | None = None
    # Semantic analysis metadata (optional, only for LLM-extracted edges)
    confidences: dict[str, dict[str, float]] | None = None  # {pmid: {relation: confidence}}
    evidences: dict[str, dict[str, str]] | None = None  # {pmid: {relation: evidence}}
    mechanism_events: dict[str, dict[str, dict]] | None = None
    claims: dict[str, list[dict]] | None = None  # {pmid: [{relation, polarity, species, system, ...}]}
    source_id: str | None = None  # Explicit source node ID for directed relationships


@dataclass
class CommunityEdge:
    _id: str
    type: str
    edge_weight: float
    pmids: set[str]
    edge_width: float | None = None
