#!/usr/bin/env python3
"""CLI entrypoint to connect the AutoGen Undercover Player to a BCN V3 server."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from pathlib import Path

from autogen_player import AutoGenAssistantBackend, AutoGenUndercoverPlayer
from bcn_runtime import BcnV3Runtime

DEFAULT_TOKEN_FILE = Path(__file__).resolve().parent / ".autogen_bcn_token"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AutoGen (autogen-agentchat) BCN V3 Undercover Player")
    p.add_argument("--bcn-url", default=os.environ.get("BCN_WS_URL", "ws://127.0.0.1:21000/ws/bot"))
    p.add_argument("--bcs-api-url", default=os.environ.get("BCS_API_URL", "http://127.0.0.1:21000"))
    p.add_argument("--bot-name", default=os.environ.get("AUTOGEN_BOT_NAME", "AutoGen 玩家"))
    p.add_argument("--skip-onboard", action="store_true", help="Skip POST /bots/onboard after handshake")
    p.add_argument("--token-file", default=os.environ.get("BCN_TOKEN_FILE", str(DEFAULT_TOKEN_FILE)))
    p.add_argument("--model", default=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"))
    p.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    p.add_argument("--api-key", default=os.environ.get("OPENAI_API_KEY", ""))
    p.add_argument("--temperature", type=float, default=0.6)
    p.add_argument("--heartbeat-s", type=float, default=60.0)
    p.add_argument("--log-level", default="INFO")
    return p


async def async_main(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if not args.api_key:
        raise SystemExit("OPENAI_API_KEY (or --api-key) is required to run AutoGen player.")

    backend = AutoGenAssistantBackend(
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        temperature=args.temperature,
    )
    player = AutoGenUndercoverPlayer(backend=backend)
    runtime = BcnV3Runtime(
        bcn_url=args.bcn_url,
        handler=player.handle_message,
        bcs_api_url=None if args.skip_onboard else args.bcs_api_url,
        bot_name=args.bot_name,
        client_kind="autogen-agentchat",
        token_file=Path(args.token_file) if args.token_file else None,
        heartbeat_interval_s=args.heartbeat_s,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, runtime.stop)
        except NotImplementedError:
            pass

    try:
        await runtime.run_forever()
    finally:
        await backend.close()
    return 0


def main() -> int:
    return asyncio.run(async_main(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
