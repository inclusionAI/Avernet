"""Storage encodings stay private to Backend; persisted addresses do not change."""

import hashlib
from importlib.util import find_spec

import pytest

from agentclaw.community.core.bot_genome.canonical import tree_digest
from agentclaw.community.core.content_store import tree as store_tree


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
    assert store_tree.canonical_tree_bytes(members) == frame
    assert store_tree.decode_tree_bytes(frame) == sorted(members)
    assert tree_digest(members) == "sha256:" + hashlib.sha256(frame).hexdigest()


@pytest.mark.parametrize("frame", [b"not a tree", b"acm-tree-v1\n1:a2:x", b"acm-tree-v1\n1:a-1:"])
def test_malformed_frames_are_not_trees(frame):
    assert store_tree.decode_tree_bytes(frame) is None


def test_worker_contract_does_not_package_store_implementation():
    assert find_spec("avernet_genome.tree") is None
    assert find_spec("avernet_genome.limits") is None
