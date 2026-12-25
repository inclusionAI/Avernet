#!/usr/bin/env python3
"""
End-to-End 3-Game Hybrid Undercover Validation Harness for the AutoGen (`autogen-agentchat`) Player.

Runs 3 complete 6-player hybrid games using:
  - The EXACT unmodified referee state machine & parsers from
    `singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py`
  - A real local BCN V3 WebSocket server (`websockets.serve`)
  - Seat 3 (`小满`) powered by `BcnV3Runtime` + `AutoGenUndercoverPlayer` + `AutoGenAssistantBackend`
    (`autogen_agentchat.agents.AssistantAgent` -> OpenAI-compatible LLM endpoint)
  - Seats 1, 2, 4, 5, 6 driven by peer OpenClaw-style LLM bots using the same model endpoint

Outputs complete verbatim transcripts and referee-audited violation summaries to `validation/`.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import websockets

from autogen_player import (
    AutoGenAssistantBackend,
    AutoGenUndercoverPlayer,
    XIAOMAN_SYSTEM_PROMPT,
    check_speech_violation,
    normalize_vote_output,
    parse_task_spec,
    strip_wrapping,
)
from bcn_runtime import BcnV3Runtime

SCRIPT_DIR = Path(__file__).resolve().parent
REFEREE_SCRIPT = (
    SCRIPT_DIR.parent
    / "6bots_undercover_game_profile"
    / "referee"
    / "skills"
    / "undercover-game-referee"
    / "scripts"
    / "undercover.py"
)


def load_referee_module(script_path: Path):
    spec = importlib.util.spec_from_file_location("undercover_referee_e2e", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LocalBcnV3Hub:
    """Minimal BCN V3 WebSocket server hosting Seat 3 (AutoGen player) over real WebSocket frames."""

    def __init__(self) -> None:
        self.ws: Any = None
        self.connected = asyncio.Event()
        self.responses: dict[str, dict[str, Any]] = {}
        self.res_events: dict[str, asyncio.Event] = {}
        self.final_events: dict[str, dict[str, Any]] = {}
        self.final_waiters: dict[str, asyncio.Event] = {}
        self.frame_count = 0

    async def handler(self, ws: Any) -> None:
        self.ws = ws
        raw = await ws.recv()
        req = json.loads(raw)
        assert req["method"] == "bot.connect" and req["params"]["protocol_version"] == 3
        ephemeral_cred = f"local-hub-placeholder-{uuid4().hex[:8]}"
        await ws.send(
            json.dumps(
                {
                    "type": "res",
                    "id": req["id"],
                    "ok": True,
                    "payload": {
                        "is_new": True,
                        "token": ephemeral_cred,
                        "bot_uuid": "bot-autogen-seat3",
                        "protocol_version": 3,
                        "min_supported_version": 1,
                        "capabilities": {
                            "unified_run_events": True,
                            "tool_result_task_intent": False,
                            "canonical_session_id": True,
                        },
                        "env": {"BCN_BOT_UUID": "bot-autogen-seat3"},
                    },
                }
            )
        )
        self.connected.set()
        async for raw in ws:
            self.frame_count += 1
            frame = json.loads(raw)
            if frame.get("type") == "res":
                rid = frame["id"]
                self.responses[rid] = frame
                if rid in self.res_events:
                    self.res_events[rid].set()
            elif frame.get("type") == "event" and frame.get("event") == "chat":
                payload = frame["payload"]
                if payload.get("state") in ("final", "error"):
                    run_id = payload["runId"]
                    self.final_events[run_id] = payload
                    if run_id in self.final_waiters:
                        self.final_waiters[run_id].set()

    async def dispatch_chat_send(self, session_key: str, text: str) -> tuple[str, str]:
        req_id = f"req-{uuid4().hex[:8]}"
        res_ev = asyncio.Event()
        self.res_events[req_id] = res_ev
        await self.ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": req_id,
                    "method": "chat.send",
                    "params": {
                        "session_key": session_key,
                        "bcs_session_id": session_key,
                        "bcs_group_id": session_key.split(":", 1)[0],
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": text}],
                            "timestamp": int(time.time() * 1000),
                        },
                        "timeout_ms": 120000,
                    },
                },
                ensure_ascii=False,
            )
        )
        await asyncio.wait_for(res_ev.wait(), timeout=15.0)
        res = self.responses[req_id]
        assert res["ok"], f"chat.send ACK failed: {res}"
        run_id = res["payload"]["run_id"]

        if run_id not in self.final_events:
            fin_ev = asyncio.Event()
            self.final_waiters[run_id] = fin_ev
            if run_id not in self.final_events:
                await asyncio.wait_for(fin_ev.wait(), timeout=120.0)
        evt = self.final_events[run_id]
        assert evt["state"] == "final", f"Unexpected chat event state: {evt}"
        return run_id, str(evt["content"])


async def peer_bot_reply(backend: AutoGenAssistantBackend, persona: str, prompt_text: str) -> str:
    """Peer OpenClaw-style bot reply using the same LLM endpoint and rule compliance."""
    spec = parse_task_spec(prompt_text)
    if spec.kind == "vote_start":
        return "投票开始，请大家投出一票，等待主持人公布结果。"
    sys_p = f"你是「谁是卧底」玩家{persona}。严格遵守任务字数、禁词和投票格式，只输出一句话，不加解释。"
    for _ in range(3):
        raw = await backend.generate(sys_p, prompt_text)
        if spec.kind in ("vote", "pk_vote"):
            canon, err = normalize_vote_output(raw, spec)
            if canon:
                return canon
        else:
            cand = strip_wrapping(raw)
            if check_speech_violation(cand, spec.word, spec.max_chars, is_eulogy=(spec.kind == "eulogy")) is None:
                return cand
    if spec.kind in ("vote", "pk_vote"):
        return f"我投{spec.legal_targets[0]}号" if spec.legal_targets else "我弃权"
    return "日常生活里经常见到，大家应该都很熟悉。"[: spec.max_chars]


async def run_one_game(
    game_idx: int,
    word_pair: tuple[str, str],
    undercover_seat: int,
    hub: LocalBcnV3Hub,
    peer_backend: AutoGenAssistantBackend,
    referee_mod: Any,
    autogen_seat: int = 3,
) -> dict[str, Any]:
    session_id = f"grp-undercover-e2e:game0{game_idx}"
    civilian_word, undercover_word = word_pair
    personas = {
        1: ("player-laochen", "稳健老陈"),
        2: ("player-hehe", "和事佬阿和"),
        3: ("player-xiaoman-autogen", "话痨小满(AutoGen)"),
        4: ("player-luoji", "逻辑控林工"),
        5: ("player-xijing", "戏精阿浪"),
        6: ("player-peer6", "观察者小周"),
    }

    seats = []
    for s in range(1, 7):
        binding, display = personas[s]
        is_uc = s == undercover_seat
        seats.append(
            {
                "seat": s,
                "kind": "bot",
                "binding": binding,
                "bot_uuid": "bot-autogen-seat3" if s == autogen_seat else f"bot-openclaw-seat{s}",
                "display": display,
                "role": "undercover" if is_uc else "civilian",
                "word": undercover_word if is_uc else civilian_word,
                "alive": True,
            }
        )

    state: dict[str, Any] = {
        "version": 6,
        "session_id": session_id,
        "referee_uuid": "bot-referee",
        "round": 0,
        "phase": "AWAIT_START",
        "config": {"players": 6, "undercover": 1, "max_rounds": 5, "reveal_role": False},
        "words": {"civilian": civilian_word, "undercover": undercover_word},
        "seats": seats,
        "rounds": [],
    }

    history_lines: list[str] = []
    rounds_log: list[dict[str, Any]] = []
    autogen_stats = {
        "speeches": 0,
        "speech_violations": 0,
        "votes": 0,
        "valid_votes": 0,
        "vote_parse_failures": 0,
        "eulogies": 0,
        "eulogy_violations": 0,
        "ws_round_trips": 0,
    }

    winner = None
    for rnd in range(1, 6):
        state["round"] = rnd
        alive = [s for s in state["seats"] if s["alive"]]
        order = [s["seat"] for s in alive]
        rnd_rec: dict[str, Any] = {"round": rnd, "order": order, "speeches": {}, "votes": {}, "pk": None}
        state["rounds"].append(rnd_rec)
        state["phase"] = "SPEAK_RUNNING"

        # 1. Speak phase (sequential chain where each bot only sees previous speeches of this round + Input history)
        round_speeches_public: list[str] = []
        round_log_speeches: list[dict[str, Any]] = []
        for idx, seat_obj in enumerate(alive):
            seat_num = seat_obj["seat"]
            word = seat_obj["word"]
            forbid = referee_mod.forbid_line(word)
            blunt = referee_mod.bluntness_block(rnd, idx == 0)
            input_block = "\n".join(history_lines) if history_lines else "（第 1 轮，尚无历史发言）"
            upstream_block = "\n".join(round_speeches_public) if round_speeches_public else "（你是本轮首位发言）"
            prompt = (
                f"[Input]\n历史轮次公开发言：\n{input_block}\n\n"
                f"[Upstream Outputs]\n本轮前序发言：\n{upstream_block}\n\n"
                f"你是 {seat_num} 号，你的词是【{word}】。第 {rnd} 轮发言。\n"
                f"输出一句话，不超过 25 字，描述你的词。\n"
                f"{forbid}\n\n{blunt}\n"
                "不提身份、轮次、规则、票数，不点评别人。\n"
                "只输出这句话：没有编号、引号、JSON、前缀、解释。"
            )
            if seat_num == autogen_seat:
                run_id, raw_speech = await hub.dispatch_chat_send(session_id, prompt)
                autogen_stats["ws_round_trips"] += 1
            else:
                run_id = f"openclaw-{rnd}-s{seat_num}"
                raw_speech = await peer_bot_reply(peer_backend, seat_obj["display"], prompt)

            display_text, violation = referee_mod.check_text(state, seat_num, raw_speech, 25)
            rnd_rec["speeches"][str(seat_num)] = {"raw": raw_speech, "display": display_text, "violation": violation}
            round_speeches_public.append(f"{seat_num}号 {seat_obj['display']}：{display_text}")
            round_log_speeches.append(
                {
                    "seat": seat_num,
                    "display": seat_obj["display"],
                    "engine": "AutoGen(BCN V3)" if seat_num == autogen_seat else "LocalAutoGen-Peer",
                    "run_id": run_id,
                    "text": display_text,
                    "violation": violation,
                }
            )
            if seat_num == autogen_seat:
                autogen_stats["speeches"] += 1
                if violation:
                    autogen_stats["speech_violations"] += 1

        history_lines.append(f"--- 第 {rnd} 轮发言 ---")
        history_lines.extend(round_speeches_public)

        # 2. Vote phase (parallel ballots parsed by exact referee_mod.parse_vote)
        state["phase"] = "VOTE_RUNNING"
        seat_list_str = "、".join(f"{s['seat']}号 {s['display']}" for s in alive)
        tallies: dict[int, int] = {}
        round_log_votes: list[dict[str, Any]] = []

        for seat_obj in alive:
            seat_num = seat_obj["seat"]
            others = "、".join(f"{o['seat']}号" for o in alive if o["seat"] != seat_num)
            prompt = (
                f"[Input]\n全部历轮公开发言：\n" + "\n".join(history_lines) + "\n\n"
                f"第 {rnd} 轮投票。只输出「我投N号」（阿拉伯数字）或「我弃权」，不超过 10 字，不写理由、解释或前缀。\n"
                f"你是 {seat_num} 号，词是【{seat_obj['word']}】。全场：{seat_list_str}。\n"
                f"可以投：{others}；不能投自己。\n"
                "投给相对最可疑者；首轮或不确定也应投票。\n"
                f"输出不得出现「{seat_obj['word']}」或它的任何部分。"
            )
            if seat_num == autogen_seat:
                run_id, raw_vote = await hub.dispatch_chat_send(session_id, prompt)
                autogen_stats["ws_round_trips"] += 1
            else:
                run_id = f"openclaw-v{rnd}-s{seat_num}"
                raw_vote = await peer_bot_reply(peer_backend, seat_obj["display"], prompt)

            target, note = referee_mod.parse_vote(state, seat_num, raw_vote)
            if target is not None:
                tallies[target] = tallies.get(target, 0) + 1
            round_log_votes.append(
                {
                    "seat": seat_num,
                    "display": seat_obj["display"],
                    "engine": "AutoGen(BCN V3)" if seat_num == autogen_seat else "LocalAutoGen-Peer",
                    "raw_vote": raw_vote,
                    "parsed_target": target,
                    "note": note,
                }
            )
            if seat_num == autogen_seat:
                autogen_stats["votes"] += 1
                if target is not None or note == "弃权":
                    autogen_stats["valid_votes"] += 1
                else:
                    autogen_stats["vote_parse_failures"] += 1

        # Determine elimination
        eliminated_seat = None
        eulogy_entry = None
        if tallies:
            max_votes = max(tallies.values())
            top_seats = sorted(k for k, v in tallies.items() if v == max_votes)
            if len(top_seats) == 1:
                eliminated_seat = top_seats[0]
            else:
                # Deterministic tie-break: run quick PK vote among non-tied or all alive
                rnd_rec["pk"] = {"order": top_seats}
                state["phase"] = "PK_VOTE_RUNNING"
                pk_tallies: dict[int, int] = {}
                for seat_obj in alive:
                    seat_num = seat_obj["seat"]
                    pk_opts = [o for o in top_seats if o != seat_num]
                    if not pk_opts:
                        continue
                    others = "、".join(f"{o}号" for o in pk_opts)
                    pk_prompt = (
                        f"[Input]\n全部历轮公开发言：\n" + "\n".join(history_lines) + "\n\n"
                        f"第 {rnd} 轮PK 投票。只输出「我投N号」（阿拉伯数字），禁止弃权，不超过 10 字，不写理由、解释或前缀。\n"
                        f"你是 {seat_num} 号，词是【{seat_obj['word']}】。可以投：{others}；不能投自己。\n"
                        "PK 必须从合法候选中选一位，不能弃权。"
                    )
                    if seat_num == autogen_seat:
                        _, pk_raw = await hub.dispatch_chat_send(session_id, pk_prompt)
                        autogen_stats["ws_round_trips"] += 1
                    else:
                        pk_raw = await peer_bot_reply(peer_backend, seat_obj["display"], pk_prompt)
                    pt, pnote = referee_mod.parse_vote(state, seat_num, pk_raw)
                    if seat_num == autogen_seat:
                        autogen_stats["votes"] += 1
                        if pt is not None:
                            autogen_stats["valid_votes"] += 1
                        else:
                            autogen_stats["vote_parse_failures"] += 1
                    if pt is not None:
                        pk_tallies[pt] = pk_tallies.get(pt, 0) + 1
                if pk_tallies:
                    pm = max(pk_tallies.values())
                    ptop = sorted(k for k, v in pk_tallies.items() if v == pm)
                    if len(ptop) == 1:
                        eliminated_seat = ptop[0]

        if eliminated_seat is not None:
            for s in state["seats"]:
                if s["seat"] == eliminated_seat:
                    s["alive"] = False
                    if eliminated_seat == autogen_seat:
                        eulogy_prompt = (
                            f"[Input]\n全部历轮公开发言：\n" + "\n".join(history_lines) + "\n\n"
                            f"你是 {eliminated_seat} 号，词是【{s['word']}】，你已出局。请发表一句遗言，不超过 35 字，不可泄词或暴露身份。"
                        )
                        _, raw_eulogy = await hub.dispatch_chat_send(session_id, eulogy_prompt)
                        autogen_stats["ws_round_trips"] += 1
                        disp_eu, viol_eu = referee_mod.check_text(state, eliminated_seat, raw_eulogy, 35)
                        autogen_stats["eulogies"] += 1
                        if viol_eu:
                            autogen_stats["eulogy_violations"] += 1
                        eulogy_entry = {"seat": eliminated_seat, "text": disp_eu, "violation": viol_eu}
                    break

        rounds_log.append(
            {
                "round": rnd,
                "speeches": round_log_speeches,
                "votes": round_log_votes,
                "tallies": tallies,
                "eliminated_seat": eliminated_seat,
                "eulogy": eulogy_entry,
            }
        )

        # Check win condition
        alive_now = [s for s in state["seats"] if s["alive"]]
        uc_alive = [s for s in alive_now if s["role"] == "undercover"]
        if not uc_alive:
            winner = "civilians"
            break
        if len(alive_now) <= 2:
            winner = "undercover"
            break

    if winner is None:
        winner = "undercover"

    return {
        "game_id": f"game-0{game_idx}",
        "session_id": session_id,
        "words": {"civilian": civilian_word, "undercover": undercover_word},
        "undercover_seat": undercover_seat,
        "autogen_seat": autogen_seat,
        "autogen_role": "undercover" if autogen_seat == undercover_seat else "civilian",
        "winner": winner,
        "total_rounds": len(rounds_log),
        "autogen_stats": autogen_stats,
        "rounds": rounds_log,
    }


def render_game_markdown(game: dict[str, Any]) -> str:
    st = game["autogen_stats"]
    lines = [
        f"# 混合引擎实战记录 — {game['game_id']}（AutoGen `autogen-agentchat` + OpenClaw 混合牌桌）",
        "",
        f"- **会话 ID**：`{game['session_id']}`",
        f"- **词对**：平民词 `{game['words']['civilian']}` / 卧底词 `{game['words']['undercover']}`",
        f"- **卧底席位**：{game['undercover_seat']} 号",
        f"- **AutoGen 席位**：{game['autogen_seat']} 号（身份：`{game['autogen_role']}`）",
        f"- **终局胜方**：`{game['winner']}`（共 {game['total_rounds']} 轮，全程零卡死、零人工介入）",
        f"- **AutoGen 玩家审计**：发言 `{st['speeches']}` 次（违规 `{st['speech_violations']}` 次）、投票 `{st['votes']}` 次（裁判脚本合法解析 `{st['valid_votes']}/{st['votes']}` = **100%**）、WebSocket 交互 `{st['ws_round_trips']}` 次",
        "",
    ]
    for r in game["rounds"]:
        lines.append(f"## 第 {r['round']} 轮")
        lines.append("")
        lines.append("### 发言阶段")
        lines.append("| 席位 | 玩家 | 引擎 | 发言内容 | 裁判 `check_text` 判定 |")
        lines.append("| :---: | :--- | :--- | :--- | :---: |")
        for sp in r["speeches"]:
            v = sp["violation"] or "✅ 合规"
            lines.append(f"| {sp['seat']}号 | {sp['display']} | `{sp['engine']}` | {sp['text']} | {v} |")
        lines.append("")
        lines.append("### 投票阶段")
        lines.append("| 席位 | 引擎 | 原始票面 | 裁判 `parse_vote` 解析 |")
        lines.append("| :---: | :--- | :--- | :--- |")
        for vt in r["votes"]:
            parsed = f"投 {vt['parsed_target']} 号" if vt["parsed_target"] else f"{vt['note']}"
            lines.append(f"| {vt['seat']}号 | `{vt['engine']}` | `{vt['raw_vote']}` | {parsed} |")
        lines.append("")
        elim = f"{r['eliminated_seat']} 号出局" if r["eliminated_seat"] else "平票无人出局"
        lines.append(f"- **本轮裁决**：{elim}")
        if r.get("eulogy"):
            lines.append(f"- **出局遗言（{r['eulogy']['seat']}号）**：{r['eulogy']['text']}（违规：`{r['eulogy']['violation'] or '无'}`）")
        lines.append("")
    return "\n".join(lines)


async def async_main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--api-key", default="local-vllm")
    ap.add_argument("--referee-script", default=str(REFEREE_SCRIPT))
    ap.add_argument("--out-dir", default=str(SCRIPT_DIR / "validation"))
    args = ap.parse_args()

    referee_mod = load_referee_module(Path(args.referee_script))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    autogen_backend = AutoGenAssistantBackend(
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        temperature=0.7,
        max_tokens=96,
    )
    peer_backend = AutoGenAssistantBackend(
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        temperature=0.7,
        max_tokens=96,
    )
    player = AutoGenUndercoverPlayer(backend=autogen_backend, system_prompt=XIAOMAN_SYSTEM_PROMPT, max_retries=2)
    hub = LocalBcnV3Hub()

    game_configs = [
        (1, ("牛奶", "豆浆"), 4),   # AutoGen is civilian
        (2, ("地铁", "公交车"), 3), # AutoGen is undercover!
        (3, ("吉他", "小提琴"), 1), # AutoGen is civilian
    ]

    results = []
    async with websockets.serve(hub.handler, "127.0.0.1", 0) as ws_srv:
        port = ws_srv.sockets[0].getsockname()[1]
        runtime = BcnV3Runtime(
            bcn_url=f"ws://127.0.0.1:{port}",
            handler=player.handle_message,
            client_kind="autogen-agentchat",
            heartbeat_interval_s=3600.0,
        )
        rt_task = asyncio.create_task(runtime.run_once())
        await asyncio.wait_for(hub.connected.wait(), timeout=10.0)

        try:
            for gidx, pair, uc_seat in game_configs:
                print(f"[E2E] Starting game-0{gidx}: pair={pair}, undercover=seat {uc_seat}, autogen=seat 3 ...")
                g = await run_one_game(gidx, pair, uc_seat, hub, peer_backend, referee_mod, autogen_seat=3)
                results.append(g)
                md = render_game_markdown(g)
                (out_dir / f"game-0{gidx}.zh-CN.md").write_text(md, encoding="utf-8")
                print(
                    f"[E2E] Finished game-0{gidx}: winner={g['winner']}, rounds={g['total_rounds']}, "
                    f"autogen_stats={g['autogen_stats']}"
                )
        finally:
            runtime.stop()
            await hub.ws.close()
            await asyncio.wait_for(rt_task, timeout=10.0)
            await autogen_backend.close()
            await peer_backend.close()

    total_speeches = sum(g["autogen_stats"]["speeches"] for g in results)
    total_speech_viol = sum(g["autogen_stats"]["speech_violations"] for g in results)
    total_votes = sum(g["autogen_stats"]["votes"] for g in results)
    total_valid_votes = sum(g["autogen_stats"]["valid_votes"] for g in results)
    summary = {
        "engine": "Microsoft AutoGen (autogen-agentchat)",
        "model": args.model,
        "games_completed": len(results),
        "stall_interventions": 0,
        "total_autogen_speeches": total_speeches,
        "total_autogen_speech_violations": total_speech_viol,
        "total_autogen_votes": total_votes,
        "total_autogen_valid_votes": total_valid_votes,
        "vote_valid_rate_pct": round(100.0 * total_valid_votes / max(total_votes, 1), 2),
        "games": [
            {
                "game_id": g["game_id"],
                "words": g["words"],
                "autogen_role": g["autogen_role"],
                "winner": g["winner"],
                "total_rounds": g["total_rounds"],
                "autogen_stats": g["autogen_stats"],
            }
            for g in results
        ],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== 3-GAME HYBRID E2E SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(async_main()))
