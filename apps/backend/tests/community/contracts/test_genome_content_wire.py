"""A worker must read stored trees and calculate the same addresses without Backend."""

import hashlib

import pytest

from agentclaw.community.core.content_store import limits as store_limits
from agentclaw.community.core.content_store import tree as store_tree
from avernet_genome import limits as wire_limits
from avernet_genome import tree as wire_tree
from avernet_genome.canonical import tree_digest


@pytest.mark.parametrize(
    ("members", "frame"),
    [
        ([], b"acm-tree-v1\n"),
        (
            [("目/a", b"\x00:"), ("a", b"")],
            b"acm-tree-v1\n1:a0:5:" + "目/a".encode() + b"2:\x00:",
        ),
    ],
)
def test_tree_bytes_are_interoperable(members, frame):
    for codec in (store_tree, wire_tree):
        assert codec.canonical_tree_bytes(members) == frame
        assert codec.decode_tree_bytes(frame) == sorted(members)
    assert tree_digest(members) == "sha256:" + hashlib.sha256(frame).hexdigest()


@pytest.mark.parametrize("frame", [b"not a tree", b"acm-tree-v1\n1:a2:x", b"acm-tree-v1\n1:a-1:"])
def test_malformed_frames_are_not_trees(frame):
    for codec in (store_tree, wire_tree):
        assert codec.decode_tree_bytes(frame) is None


def test_wire_address_and_audit_bounds_match_the_store():
    assert wire_limits.MAX_AUDIT_ACTOR_CHARS == store_limits.MAX_AUDIT_ACTOR_CHARS
    address = "sha256:" + "ab" * 32
    for limits in (store_limits, wire_limits):
        assert limits.DIGEST_RE.fullmatch(address)
        assert not limits.DIGEST_RE.fullmatch(address + "\n")
        assert not limits.DIGEST_RE.fullmatch("sha256:" + "AB" * 32)
