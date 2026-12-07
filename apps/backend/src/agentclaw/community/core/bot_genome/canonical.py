"""Shared Genome JSON identity; only Backend hashes Content Store directories."""

from avernet_genome.canonical import (
    MAX_SAFE_INTEGER as MAX_SAFE_INTEGER,
    NotCanonicalizable as NotCanonicalizable,
    as_json as as_json,
    canonicalize as canonicalize,
    encode_segment as encode_segment,
    is_canonical_gene_path as is_canonical_gene_path,
    loads_strict as loads_strict,
    revision_id as revision_id,
    sha256_digest as sha256_digest,
)
from agentclaw.community.core.content_store import canonical_tree_bytes


def tree_digest(files: list[tuple[str, bytes]]) -> str:
    """Digest of a directory: its ``acm-tree-v1`` encoding (README §3.4)."""
    return sha256_digest(canonical_tree_bytes(files))
