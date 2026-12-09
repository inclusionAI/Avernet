"""Expose avernet_e2e fixtures for harness self-tests."""

from __future__ import annotations

import sys
from pathlib import Path

_E2E_DIR = str(Path(__file__).resolve().parent)
if _E2E_DIR not in sys.path:
    sys.path.insert(0, _E2E_DIR)

from avernet_e2e.plugin import (  # noqa: E402, F401
    e2e_recorder,
    pytest_configure,
    resource_registry,
    sim_api,
)
