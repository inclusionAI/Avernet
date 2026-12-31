"""Composition root for the standalone player."""

import argparse
import asyncio
import logging

from .config import load_settings
from .engine import DSPyPlayer, create_lm
from .transport import Connection, ProtocolError


def main() -> int:
    parser = argparse.ArgumentParser(description="Join Avernet as a tool-free DSPy player")
    parser.parse_args()
    # Keep provider and transport diagnostics (including prompts and credentials) off the console.
    log = logging.getLogger("dspy_player")
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addHandler(logging.StreamHandler())
    for name in ("dspy", "httpx", "httpcore", "websockets", "lm15"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    try:
        settings = load_settings()
    except (ValueError, KeyError):
        log.error("Check BCS_URL, OPENAI_BASE_URL, OPENAI_MODEL and exactly one API key variable")
        return 2
    try:
        asyncio.run(Connection(settings, DSPyPlayer(create_lm(settings))).run())
    except KeyboardInterrupt:
        return 0
    except ProtocolError as exc:
        log.error("%s", exc)
    except Exception as exc:
        log.error("Startup or protocol failure (%s)", type(exc).__name__)
    return 1
