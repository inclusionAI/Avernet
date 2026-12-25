"""CLI entrypoint, live model smoke test, and JSONL transcript recorder."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time
from pathlib import Path

from crewai_undercover_player.config import PlayerConfig, load_config
from crewai_undercover_player.parser import SpeechTask, UpstreamSpeech, VoteTask
from crewai_undercover_player.player import CrewAIUndercoverPlayer, PlayerTurnResult, build_llm
from crewai_undercover_player.protocol import BcnV3Client
from crewai_undercover_player.rules import parse_strict_vote, validate_speech

logger = logging.getLogger(__name__)


def _append_transcript(path: Path, result: PlayerTurnResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts_ms": int(time.time() * 1000),
        "session_id": result.session_id,
        "node_id": result.node_id,
        "task_kind": result.task_kind,
        "char_len": len(result.text),
        "text": result.text,
        "attempts": result.attempts,
        "retries": result.retries,
        "used_fallback": result.used_fallback,
        "violations": result.violations,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


async def run_model_smoke_check(config: PlayerConfig) -> int:
    """Verify configured live model against synthetic speech, regular vote, and PK vote."""
    llm = build_llm(config)
    player = CrewAIUndercoverPlayer(
        llm=llm,
        persona_key=config.player_persona,
        max_validation_retries=config.max_validation_retries,
    )

    speech_task = SpeechTask(
        session_id="smoke:00000001",
        node_id="speak_2",
        seat=2,
        word="咖啡",
        round_num=1,
        is_pk=False,
        max_chars=25,
        bluntness=4,
        is_first_speaker=False,
        public_history="",
        upstream_speeches=[
            UpstreamSpeech(node_id="speak_1", content="熬夜加班的时候特别需要它提神。")
        ],
        instruction=(
            "你是 2 号，你的词是【咖啡】。第 1 轮发言。\n"
            "输出一句话，不超过 25 字，描述你的词。\n"
            "不得出现「咖啡」；也不得把它的字拆到一句里说全；不许拼音、英文、谐音。"
        ),
    )
    vote_task = VoteTask(
        session_id="smoke:00000001",
        node_id="vote_2",
        seat=2,
        word="咖啡",
        round_num=1,
        is_pk=False,
        allow_abstain=True,
        allowed_seats=[1, 3, 4],
        alive_roster="1号 老陈、2号 小满、3号 林工、4号 阿浪",
        public_history=(
            "第1轮 1号 老陈：「早上醒来经常喝一杯热乎的。」\n"
            "第1轮 2号 小满：「下午犯困闻到香气就会精神点。」\n"
            "第1轮 3号 林工：「泡的时候讲究水温和茶叶舒展。」\n"
            "第1轮 4号 阿浪：「写代码手边总离不了这一杯。」"
        ),
        instruction="第 1 轮投票。只输出「我投N号」（阿拉伯数字）或「我弃权」，不超过 10 字。",
    )
    pk_vote_task = VoteTask(
        session_id="smoke:00000001",
        node_id="vote_2",
        seat=2,
        word="咖啡",
        round_num=1,
        is_pk=True,
        allow_abstain=False,
        allowed_seats=[1, 3],
        alive_roster="1号 老陈、2号 小满、3号 林工、4号 阿浪",
        public_history=vote_task.public_history,
        instruction="第 1 轮PK 投票。只输出「我投N号」（阿拉伯数字），禁止弃权，不超过 10 字。",
    )

    speech_res = await player.handle_task(speech_task)
    vote_res = await player.handle_task(vote_task)
    pk_res = await player.handle_task(pk_vote_task)

    s_check = validate_speech(speech_res.text, own_word="咖啡", max_chars=25)
    v_check = parse_strict_vote(
        vote_res.text, own_seat=2, allowed_seats=[1, 3, 4], allow_abstain=True
    )
    p_check = parse_strict_vote(
        pk_res.text, own_seat=2, allowed_seats=[1, 3], allow_abstain=False
    )

    print(
        f"[1/3] Speech   ({len(speech_res.text)} chars, fallback={speech_res.used_fallback}): "
        f"{speech_res.text}"
    )
    print(f"[2/3] Vote     (fallback={vote_res.used_fallback}): {vote_res.text}")
    print(f"[3/3] PK Vote  (fallback={pk_res.used_fallback}): {pk_res.text}")

    if s_check.valid and v_check.valid and p_check.valid:
        print("Live model smoke passed (3/3 cases)")
        return 0
    print(
        f"Live model smoke failed: speech={s_check.reason}, "
        f"vote={v_check.reason}, pk={p_check.reason}"
    )
    return 1


async def _run_bot(config: PlayerConfig) -> int:
    llm = build_llm(config)
    player = CrewAIUndercoverPlayer(
        llm=llm,
        persona_key=config.player_persona,
        max_validation_retries=config.max_validation_retries,
    )

    def _record(result: PlayerTurnResult) -> None:
        logger.info(
            "Turn complete kind=%s session=%s node=%s len=%d retries=%d fallback=%s text=%s",
            result.task_kind,
            result.session_id,
            result.node_id,
            len(result.text),
            result.retries,
            result.used_fallback,
            result.text,
        )
        if config.transcript_path is not None:
            _append_transcript(config.transcript_path, result)

    client = BcnV3Client(config=config, player=player, on_turn_result=_record)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            # Windows event loop lacks add_signal_handler; KeyboardInterrupt handles Ctrl+C.
            pass

    try:
        await client.run_forever(stop_event=stop_event)
    except KeyboardInterrupt:
        stop_event.set()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crewai-undercover-player",
        description="CrewAI Undercover player connecting to Avernet via BCN V3 WebSocket",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="Path to .env configuration file (default: .env)",
    )
    parser.add_argument(
        "--check-model",
        action="store_true",
        help="Run a 3-case live model smoke check (speech, regular vote, PK vote) and exit",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = load_config(env_file=args.env_file)
    if args.check_model:
        return asyncio.run(run_model_smoke_check(config))
    return asyncio.run(_run_bot(config))


if __name__ == "__main__":
    sys.exit(main())
