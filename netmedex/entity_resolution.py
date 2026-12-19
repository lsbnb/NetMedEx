"""Separate original entity IDs from gene aliases and orthology evidence."""

import re
import unicodedata


def token(word):
    return re.sub(r"[\s‐‑–−-]+", "", unicodedata.normalize("NFKC", word).casefold())


def gene_id(node):
    key, _, kind = node.partition("_")
    return key if key.isdecimal() and kind in ("Gene", "Protein") else None


class GeneResolver:
    def __init__(self, table):
        self.genes = table["genes"]
        self.lookup = table["lookup"]

    def resolve(self, name, taxon):
        values = self.lookup.get(str(taxon), {}).get(token(name), [])
        return values[0] if len(values) == 1 else None

    def describe(self, node, accession):
        key = gene_id(node)
        g = self.genes.get(key)
        if not g:
            return {
                "id": node,
                "symbol": accession,
                "taxon": "",
                "label": "unmapped" if key else "non_gene",
            }
        label = accession.partition("_")[2]
        ids = self.lookup[g["taxon"]].get(token(label), [])
        kind = (
            "symbol"
            if token(g["symbol"]) == token(label)
            else "alias"
            if ids == [key]
            else "ambiguous"
            if key in ids
            else "unverified"
        )
        return {"id": node, "symbol": g["symbol"], "taxon": g["taxon"], "label": kind}

    def direct(self, a, b):
        x, y = self.genes[a], self.genes[b]
        return (
            x["taxon"] != y["taxon"]
            and x["orthologs"].get(y["taxon"]) == [b]
            and y["orthologs"].get(x["taxon"]) == [a]
        )

    def compare(self, left, right):
        if left == right:
            return "exact"
        a, b = gene_id(left), gene_id(right)
        if not a or not b:
            return "different"
        if a == b:
            return "same_gene"
        if a not in self.genes or b not in self.genes:
            return "unmapped"
        x, y = self.genes[a], self.genes[b]
        if x["taxon"] == y["taxon"]:
            return "different"
        if self.direct(a, b):
            return "direct"
        if y["taxon"] in x["orthologs"] or x["taxon"] in y["orthologs"]:
            return "ambiguous"
        human = x["orthologs"].get("9606", [])
        if (
            len(human) == 1
            and human == y["orthologs"].get("9606")
            and human[0] in self.genes
            and self.direct(a, human[0])
            and self.direct(b, human[0])
        ):
            return "shared_human"
        return "unresolved"


def chain_class(relations):
    if not relations or any(
        x not in ("exact", "same_gene", "direct", "shared_human") for x in relations
    ):
        return "unresolved"
    return next((r for r in ("shared_human", "direct", "same_gene") if r in relations), "exact")
