"""Module execution entrypoint for python -m crewai_undercover_player."""

from __future__ import annotations

import sys

from crewai_undercover_player.cli import main

if __name__ == "__main__":
    sys.exit(main())
