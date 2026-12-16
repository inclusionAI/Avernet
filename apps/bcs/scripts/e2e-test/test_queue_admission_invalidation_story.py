"""Pytest adapter that runs the admission-invalidation story end to end.

The story itself needs a built BCS binary, so plain pytest collection must not
depend on one being present: the single test resolves the binary the same way
e2e.sh does (BCS_BIN override, else apps/bcs/target/debug/bcs) and fails with
the build hint when that binary is genuinely absent. Driving the story module
in-process keeps the deterministic admission journey inside the ordinary pytest
tooling (``python -m pytest``), so a plain Python test runner exercises the
same production path the shared-stack suite drives through e2e.sh.
"""

from __future__ import annotations

import os
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))

sys.path.insert(0, HERE)

import queue_admission_invalidation_story as story  # noqa: E402


def test_queue_admission_invalidation_story_journey(capsys) -> None:
    binary = os.environ.get("BCS_BIN") or os.path.join(
        os.path.dirname(os.path.dirname(HERE)), "target", "debug", "bcs")
    assert os.path.isfile(binary), (
        "BCS binary not built; run `cargo build -p bcs` or set BCS_BIN "
        f"(looked at {binary})")
    with mock.patch.object(sys, "argv",
                           [os.path.join(HERE, "queue_admission_invalidation_story.py"),
                            "--binary", binary]):
        story.main()
    output = capsys.readouterr().out
    assert "Queue admission invalidation story:" in output, \
        "story must report its settled check count"
