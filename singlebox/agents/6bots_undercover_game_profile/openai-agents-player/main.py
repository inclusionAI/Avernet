"""Run the Agents SDK player with an existing BCN Bot identity."""

import argparse
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from agents import set_tracing_disabled
from openai import AsyncOpenAI
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from bcn import BotConnection, HandshakeError, audit
from player import AgentsPlayer, parse_task


class CheckFailed(RuntimeError):
    """A setup check failed before the player joined a game."""


@dataclass(frozen=True)
class Settings:
    bcn_url: str
    bot_id: str
    bcn_token: str = field(repr=False)
    model: str
    model_url: str | None
    model_key: str = field(repr=False)
    check_only: bool = False
    model_api: str = "responses"


def settings() -> Settings:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-file", required=True, type=Path, help="BCN .bcs/session.json for this player")
    parser.add_argument("--bcn-url", help="Override the WebSocket URL from the session file")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", "gpt-6-luna"))
    apis = ("responses", "chat-completions")
    parser.add_argument("--model-api", choices=apis, default=os.environ.get("OPENAI_MODEL_API", "responses"))
    parser.add_argument("--check", action="store_true", help="Check BCN V3 and the selected model API, then exit")
    args = parser.parse_args()
    if args.model_api not in apis:
        parser.error("OPENAI_MODEL_API must be responses or chat-completions")
    try:
        session = json.loads(args.session_file.read_text(encoding="utf-8"))
        url = args.bcn_url or session["bcs_url"]
        bot_id = session["bot_uuid"]
        token = session["token"]
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("session file must contain bcs_url, bot_uuid and token")
    if not all(isinstance(value, str) and value.strip() for value in (url, bot_id, token, args.model)):
        parser.error("missing session value or model")
    endpoint = urlsplit(url)
    if endpoint.scheme not in {"ws", "wss"} or not endpoint.hostname or endpoint.username or endpoint.password:
        parser.error("BCN requires a WebSocket URL without embedded credentials")
    model_key = os.environ.get("OPENAI_API_KEY")
    if not model_key:
        parser.error("OPENAI_API_KEY is required")
    return Settings(url, bot_id, token, args.model, os.environ.get("OPENAI_BASE_URL"), model_key, args.check,
                    args.model_api)


async def check(config: Settings, player: AgentsPlayer) -> None:
    try:
        async with connect(config.bcn_url, open_timeout=15, close_timeout=2) as socket:
            bot = BotConnection(socket, config.bot_id, player, OrderedDict())
            await bot.handshake(config.bcn_token)
    except (OSError, ConnectionClosed, InvalidHandshake, asyncio.TimeoutError, ValueError) as error:
        raise CheckFailed(f"BCN WebSocket check failed ({type(error).__name__})") from None

    fixture = parse_task(
        '[State Machine Task]\nnode_id: vote_1\n\n[Input]\n'
        '{"round":1,"history":[{"round":1,"speeches":[{"seat":2,"text":"雨水落下时会洇开。"}]}]}'
        '\n\n[Instruction]\n第 1 轮 PK 投票。\n你是 1 号，词是【铅笔】。\n可以投：2号；不能投自己。'
    )
    try:
        await asyncio.wait_for(player(fixture, "setup-check", audit), timeout=45)
    except Exception as error:
        api_name = "Responses" if config.model_api == "responses" else "Chat Completions"
        raise CheckFailed(f"{api_name} check failed ({type(error).__name__})") from None
    audit("check_passed", protocol_version=3, model=config.model, model_api=config.model_api)


async def run(config: Settings) -> None:
    set_tracing_disabled(True)
    async with AsyncOpenAI(api_key=config.model_key, base_url=config.model_url, max_retries=1) as client:
        player = AgentsPlayer(client, config.model, config.model_api)
        if config.check_only:
            await check(config, player)
            return
        terminal_runs: OrderedDict[str, str] = OrderedDict()
        delay = 1
        while True:
            try:
                async with connect(config.bcn_url, open_timeout=15) as socket:
                    bot = BotConnection(socket, config.bot_id, player, terminal_runs)
                    await bot.serve(config.bcn_token)
            except HandshakeError as error:
                if str(error) != "already_connected":
                    raise
                audit("reconnect", reason="already_connected", delay_seconds=delay)
            except (OSError, ConnectionClosed, asyncio.TimeoutError) as error:
                if isinstance(error, ConnectionClosed):
                    delay = 1
                audit("reconnect", reason=type(error).__name__, delay_seconds=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run(settings()))
    except KeyboardInterrupt:
        pass
    except (HandshakeError, CheckFailed) as error:
        raise SystemExit(str(error))
