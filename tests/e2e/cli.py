#!/usr/bin/env python3
"""Thin wrapper invoking avernet_e2e.cli from repository root."""

from __future__ import annotations

import sys
from pathlib import Path

_E2E_DIR = str(Path(__file__).resolve().parent)
if _E2E_DIR not in sys.path:
    sys.path.insert(0, _E2E_DIR)

from avernet_e2e.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
