"""Run the Agents SDK player with an existing BCN Bot identity."""

import argparse
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field, replace
import json
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from agents import set_tracing_disabled
from openai import APIStatusError, AsyncOpenAI
from websockets.asyncio.client import connect, process_exception
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from bcn import BotConnection, HandshakeError, RunHistory, audit
from evidence.check_exclusive import DENIED, membership, valid_session
from player import AgentsPlayer, InvalidOutput, parse_task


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
    speech_reasoning: str = "auto"
    vote_reasoning: str = "auto"
    model_only: bool = False
    scope: str | None = None
    registry: str | None = None


def settings() -> Settings:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-file", required=True, type=Path, help="BCN .bcs/session.json for this player")
    parser.add_argument("--scope", help="Further restrict the worker to this group or practice session")
    parser.add_argument("--expected-bot", help="Require this Bot identity after handoff")
    parser.add_argument("--bcn-url", help="Override the WebSocket URL from the session file")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", "gpt-6-luna"))
    apis = ("responses", "chat-completions")
    parser.add_argument("--model-api", choices=apis, default=os.environ.get("OPENAI_MODEL_API", "responses"))
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", action="store_true", help="Check BCN V3, a short speech and a PK ballot, then exit")
    checks.add_argument("--check-model", action="store_true", help="Check speech and PK voting before replacing the live Bot")
    modes = ("auto", "provider", "none")
    for kind in ("speech", "vote"):
        parser.add_argument(f"--{kind}-reasoning", choices=modes,
                            default=os.environ.get(f"OPENAI_{kind.upper()}_REASONING", "auto"))
    args = parser.parse_args()
    for kind, mode in (("vote", args.vote_reasoning), ("speech", args.speech_reasoning)):
        if mode not in modes:
            parser.error(f"OPENAI_{kind.upper()}_REASONING must be auto, provider or none")
        if mode == "none" and args.model_api != "chat-completions":
            parser.error(f"--{kind}-reasoning none requires chat-completions")
    if args.model_api not in apis:
        parser.error("OPENAI_MODEL_API must be responses or chat-completions")
    try:
        session = json.loads(args.session_file.read_text(encoding="utf-8"))
        registry = session["bcs_url"]
        url = args.bcn_url or registry
        bot_id = session["bot_uuid"]
        token = session["token"]
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("session file must contain bcs_url, bot_uuid and token")
    if not all(isinstance(value, str) and value.strip() for value in (url, registry, bot_id, token, args.model)):
        parser.error("missing session value or model")
    if args.expected_bot is not None and args.expected_bot != bot_id:
        parser.error(DENIED)
    endpoint = urlsplit(url)
    if endpoint.scheme not in {"ws", "wss"} or not endpoint.hostname or endpoint.username or endpoint.password:
        parser.error("BCN requires a WebSocket URL without embedded credentials")
    model_key = os.environ.get("OPENAI_API_KEY")
    if not model_key:
        parser.error("OPENAI_API_KEY is required")
    return Settings(url, bot_id, token, args.model, os.environ.get("OPENAI_BASE_URL"), model_key, args.check,
                    args.model_api, args.speech_reasoning, args.vote_reasoning, args.check_model, args.scope, registry)


async def check(config: Settings, player: AgentsPlayer) -> None:
    if not config.model_only:
        try:
            async with connect(config.bcn_url, open_timeout=15, close_timeout=2) as socket:
                bot = BotConnection(socket, config.bot_id, player, OrderedDict())
                await bot.handshake(config.bcn_token)
        except (OSError, ConnectionClosed, InvalidHandshake, asyncio.TimeoutError, ValueError) as error:
            raise CheckFailed(f"BCN WebSocket check failed ({type(error).__name__})") from None

    speech = parse_task(
        '[State Machine Task]\nnode_id: speak_1\n\n[Input]\n{"round":1}\n\n[Instruction]\n'
        '你是 1 号，词是【铅笔】。第 1 轮发言。输出一句话，不超过 25 字，描述你的词。'
    )
    vote = parse_task(
        '[State Machine Task]\nnode_id: vote_1\n\n[Input]\n'
        '{"round":1,"history":[{"round":1,"speeches":[{"seat":2,"text":"雨水落下时会洇开。"},'
        '{"seat":3,"text":"写错了可以擦掉。"}]}]}'
        '\n\n[Instruction]\n第 1 轮 PK 投票。\n你是 1 号，词是【铅笔】。\n可以投：2号、3号；不能投自己。'
    )
    api_name = "Responses" if config.model_api == "responses" else "Chat Completions"
    action = "speech"
    # A small model may still be generating its first ballot after 45 seconds.
    task_timeout = 120
    try:
        speech = replace(speech, deadline=time.monotonic() + task_timeout)
        line = await asyncio.wait_for(player(speech, "setup-check", audit), timeout=task_timeout)
        action = "PK vote"
        vote = replace(vote, deadline=time.monotonic() + task_timeout)
        ballot = await asyncio.wait_for(player(vote, "setup-check", audit), timeout=task_timeout)
    except APIStatusError as error:
        if error.code == "model_not_found":
            raise CheckFailed(f"{api_name} {action} check failed (HTTP {error.status_code}, model_not_found). "
                              "Set OPENAI_MODEL to a model available to this credential.") from None
        raise CheckFailed(f"{api_name} {action} check failed (HTTP {error.status_code}, {type(error).__name__})") from None
    except InvalidOutput as error:
        rule = str(error)
        known = {"speech_length", "speech_format", "speech_secret", "vote_model_output", "vote_target",
                 "vote_evidence_ranking", "vote_evidence_refs", "vote_evidence_json", "vote_evidence_turn",
                 "vote_evidence_repeat"}
        reason = f", {rule}" if rule in known else ""
        raise CheckFailed(f"{api_name} {action} check failed (InvalidOutput{reason})") from None
    except Exception as error:
        raise CheckFailed(f"{api_name} {action} check failed ({type(error).__name__})") from None
    fields = dict(model=config.model, model_api=config.model_api, speech_chars=len(line), pk_vote=ballot)
    if not config.model_only:
        fields["protocol_version"] = 3
    audit("model_check_passed" if config.model_only else "check_passed", **fields)


async def run(config: Settings) -> None:
    set_tracing_disabled(True)
    initial = None

    def verify():
        nonlocal initial
        current = membership(config.registry or config.bcn_url, config.bot_id, config.bcn_token)
        if initial and current != initial:
            raise CheckFailed(DENIED)
        if config.scope not in (None, current[0]) and not valid_session(config.scope, current[0]):
            raise CheckFailed(DENIED)
        initial = current
        return config.scope or current[0]

    async with AsyncOpenAI(api_key=config.model_key, base_url=config.model_url, max_retries=1) as client:
        player = AgentsPlayer(client, config.model, config.model_api, speech_reasoning=config.speech_reasoning,
                              vote_reasoning=config.vote_reasoning)
        if config.check_only or config.model_only:
            if not config.model_only:
                verify()
            await check(config, player)
            return
        history: RunHistory = OrderedDict()
        delay = 1
        while True:
            try:
                scope = verify()
                async with connect(config.bcn_url, open_timeout=15) as socket:
                    bot = BotConnection(socket, config.bot_id, player, history, scope=scope, verify=verify)
                    await bot.serve(config.bcn_token)
            except HandshakeError as error:
                if str(error) != "already_connected":
                    raise
                audit("reconnect", reason="already_connected", delay_seconds=delay)
            except (OSError, ConnectionClosed, InvalidHandshake, asyncio.TimeoutError) as error:
                if isinstance(error, InvalidHandshake) and process_exception(error) is not None:
                    raise
                if isinstance(error, ConnectionClosed):
                    delay = 1
                audit("reconnect", reason=type(error).__name__, delay_seconds=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # The request URL can contain a private route. Both transports log it at INFO.
    for transport in ("httpx", "httpx2"):
        logging.getLogger(transport).setLevel(logging.WARNING)
    try:
        asyncio.run(run(settings()))
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError):
        raise SystemExit(DENIED) from None
    except (HandshakeError, CheckFailed) as error:
        raise SystemExit(str(error))
