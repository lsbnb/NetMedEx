from __future__ import annotations

from typing import TypedDict


class Headers(TypedDict):
    use_mesh_vocabulary: str


USE_MESH_VOCABULARY = "USE-MESH-VOCABULARY"

HEADERS = Headers(use_mesh_vocabulary=USE_MESH_VOCABULARY)

# Key-value headers ("##KEY: value") recording how a PubTator file was retrieved,
# so a network built from the file later (CLI or upload) knows its query.
QUERY_HEADER = "QUERY"
PUBTATOR_QUERY_HEADER = "PUBTATOR-QUERY"
_KV_SEPARATOR = ": "


def make_kv_header(key: str, value: str) -> str:
    """One-line ``KEY: value`` header (newlines in ``value`` are flattened)."""
    return f"{key}{_KV_SEPARATOR}{' '.join(str(value).split())}"


def parse_kv_headers(headers: list[str]) -> dict[str, str]:
    """``{KEY: value}`` for the key-value headers among ``headers``."""
    out = {}
    for header in headers or []:
        key, sep, value = header.partition(_KV_SEPARATOR)
        if sep and key.strip() and key.strip().isupper():
            out[key.strip()] = value.strip()
    return out


def read_file_headers(path) -> list[str]:
    """Header lines (without the ``##`` prefix) at the top of a PubTator file."""
    headers = []
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if not line.startswith("##"):
                    break
                headers.append(line[2:].strip())
    except OSError:
        pass
    return headers
