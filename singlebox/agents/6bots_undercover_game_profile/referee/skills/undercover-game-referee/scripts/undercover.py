#!/usr/bin/env python3
"""谁是卧底 · 裁判事实层。

裁判 Bot 的所有游戏状态读写、随机、渲染和判定都通过本脚本完成。
模型只负责把渲染好的内容交给工具，以及用主持人的口吻说话。

两条不变量：
  1. 除 render-* / reveal / my-word 和 init 的 human_word 外，任何子命令的 stdout
     都不包含词语和身份。这样即使把命令输出原样贴进群聊也不会泄密。
     human_word 是唯一的例外，给的只有**人类玩家自己那个词**：群聊是裁判和人类的
     私密双人频道，Bot 一个字都看不到，所以把它念给人类是安全的。
  2. render-speak-run / render-vote-run 把含词的 YAML 写进文件、只打印路径，
     词一次都不经过模型的输出通道。

begin / open-round / open-vote 会自己调 bcs-cli（认证仍由 CLI 负责，本脚本不碰
token）。把探测、渲染、提交合成一条命令不是为了省事：裁判的每一次工具调用和它的
输出都会被转发成群里的事件，来回越多、人类看到的无关文字越多；运行直接从玩家节点开始，主持人只播报返回的公开开场。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time
from functools import cache
from pathlib import Path
from typing import Any

# Tests and the standalone simulator can import the CLI directly by file path.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import uc_state
from uc_state import (
    DEFAULT_CONFIG, EULOGY_MAX_CHARS, HUMAN_NODE_TIMEOUT_MS, JsonArgumentParser, NEXT_ACTION,
    RUN_SLOT_RETRIES, RUN_SLOT_WAIT_S, SPEECH_MAX_CHARS, STATE_VERSION, SUBMITTED_NEXT_ACTION,
    alive_seats, current_stage, die, emit, is_pk, load_state, locked, resolve_group, resolve_session,
    save_state, skill_dir, state_path,
)
from uc_rules import (
    bluntness_block, check_text, cmd_mask, cmd_my_word, cmd_parse_vote, parse_vote,
    public_history, public_vote_history, render_ping, set_speeches, set_votes,
)
from uc_graph import (
    PANEL_COMPONENT, UI_CONTEXT_CLOSE, UI_CONTEXT_OPEN, panel_tab_metadata, public_panel_projection,
    render_speak_yaml, render_vote_yaml,
)
from uc_runs import (
    MESSAGES, RUNNING, SubmissionRejected, cmd_render_speak_run, cmd_render_vote_run, commit_outputs,
    confirm_submission, continuation_blocker, decision,
    is_notice, notice_session, prepare_speak_run, prepare_submission, prepare_vote_run, reconcile, retry_count,
    reveal_blocker,
)


def _bcs_env() -> dict[str, str]:
    """Build the environment for bcs-cli subprocesses.

    bcs-cli reads BOT_DATA_DIR to locate .bcs/session.json. Normalize
    OPENCLAW_DATA_DIR and the home fallback just like game_dir() does,
    while leaving credential discovery and precedence to the CLI.
    """
    env = os.environ.copy()
    if not env.get("BOT_DATA_DIR"):
        env["BOT_DATA_DIR"] = env.get("OPENCLAW_DATA_DIR") or str(Path.home() / ".openclaw")
    return env


def bcs_cli(*args: str, timeout: int = 90) -> tuple[int, str, str]:
    cmd = ["bcs-cli", *args]
    launching = args[:3] == ("--json", "collaborate", "run")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_bcs_env())
    except (FileNotFoundError, PermissionError):
        if launching:
            raise SubmissionRejected() from None
        die(
            "NO_BCS_CLI",
            "运行环境未提供 bcs-cli。停止本次激活，报告运行环境未就绪，由维护者修复。",
        )
    except subprocess.TimeoutExpired:
        if launching:
            return 1, "", ""  # The POST may already have succeeded. Reconcile by submission ID.
        die("BCS_CLI_TIMEOUT", f"bcs-cli {args[0] if args else ''} 超过 {timeout} 秒没返回。")
    if r.returncode != 0 and not launching:
        diagnostic = r.stdout + "\n" + r.stderr
        if re.search(r"\b401\b|unauthorized|valid bot token is required", diagnostic, re.IGNORECASE):
            die("BCS_AUTH_FAILED", "BCS 未能认证当前 Bot。停止本次激活，请维护者检查原 Bot 的运行时认证与容器身份；不重新 connect、不查找或传递 token。")
        if re.search(r"\b403\b|forbidden", diagnostic, re.IGNORECASE):
            die("BCS_FORBIDDEN", "当前 Bot 无权执行此 BCS 操作。停止本次激活，请维护者核对当前会话角色与授权。")
    return r.returncode, r.stdout, r.stderr


def last_json(text: str) -> dict[str, Any] | None:
    """bcs-cli 有时在 JSON 前面打日志行、有时又是缩进过的多行 JSON，两种都要认。"""
    t = (text or "").strip()
    if not t:
        return None
    try:
        whole = json.loads(t)
        if isinstance(whole, dict):
            return whole
    except ValueError:
        pass
    dec = json.JSONDecoder()
    found = None
    idx = t.find("{")
    while idx != -1:
        try:
            obj, end = dec.raw_decode(t[idx:])
        except ValueError:
            idx = t.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            found = obj
            idx = t.find("{", idx + end)
        else:
            idx = t.find("{", idx + 1)
    return found


def query_bcs(*args: str) -> dict[str, Any]:
    """Only successful structured responses can authorize or confirm a submission."""
    code, out, err = bcs_cli("--json", *args)
    if code:
        if args[:2] == ("collaborate", "run"):
            # Only the CLI's exact POST error envelope is a candidate. A 403
            # diagnostic or even a real 4xx after creation proves nothing.
            match = re.fullmatch(r"Error: Start session state-machine run failed \(4\d\d [^)\n]+\): (\{.*\})\n?", err)
            if match:
                try:
                    body = json.loads(match[1])
                except ValueError:
                    return {}
                if isinstance(body.get("rejected_submission_id"), str):
                    raise SubmissionRejected(body["rejected_submission_id"])
        if args[-1] == "--result" and "State-machine request failed (404 " in err:
            return {"error": "not_found"}
        return {}
    try:
        data = json.loads(out)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def require_run_slot(session_id: str, group_id: str, referee: str,
                     busy: tuple[str, str] | None = None) -> None:
    """一个 session 同时只能有一个自定义协作运行，只认服务端返回的 allowed。

    退避重试放在脚本里，不放在裁判身上：自动开投是被汇总稿的回灌唤醒的，那时发言
    运行可能刚收尾、槽位还没释放。让模型「等几秒再试一次」等于多烧一个来回，还会
    在群里多留一段无关文字。

    退避扛的只是「上一个运行刚收尾」那几秒的竞态。扛不过去时故障就换了一种性质，
    所以 `busy` 让调用方替换退避用尽之后的错误码和文案——见 SELF_LOCK。
    """
    for attempt in range(RUN_SLOT_RETRIES):
        data = query_bcs("collaborate", "permission", "--session", session_id)
        if not isinstance(data.get("allowed"), bool):
            die("PERMISSION_UNREADABLE", "协作权限查询失败或响应不符合契约。停止本次激活，由维护者检查 CLI 与服务版本。")
        if (data.get("session_id"), data.get("group_id"), data.get("caller_bot_id")) != (session_id, group_id, referee):
            die("PERMISSION_MISMATCH", "授权会话、群或主持人不一致，停止提交。")
        if data["allowed"] and not data.get("active_run_id"):
            return
        if attempt < RUN_SLOT_RETRIES - 1:
            time.sleep(RUN_SLOT_WAIT_S)
    err_code, tail = busy or (
        "RUN_SLOT_BUSY",
        "上一个运行还活着，本次什么都没改。回一句还在等谁，结束激活。",
    )
    die(
        err_code,
        f"等了 {RUN_SLOT_RETRIES} 次服务端仍不放行。" + tail,
        waited_seconds=RUN_SLOT_WAIT_S * (RUN_SLOT_RETRIES - 1),
    )


# 两个运行的末节点（collect / tally）都是裁判自己的，而运行要等那次激活结束才算完成、
# 协作槽位才释放。裁判如果在末节点里就去提交下一个运行，就成了「它等槽位、槽位等它」：
# 重试、sleep、轮询只会让那次激活一直不结束，运行永远完不成，整局死在那一步。
# 2026-08-30 第 2 轮就是这样——collect 节点里跑了 open-vote，重试、sleep 10、sleep 20、
# 轮询，一路到节点超时。退避扛的是「上一个运行刚收尾」那几秒的竞态；扛不过去时故障已经
# 换了一种性质，所以换一个错误码，并把「不要重试」说死。
SELF_LOCK = {
    # phase: (错误码, 还没收尾的那个运行, 末节点名, 那个节点的稿子)
    "AWAIT_VOTE_START": ("IN_COLLECT_NODE", "发言", "本轮发言汇总", "汇总稿"),
    "AWAIT_NEXT_ROUND": ("IN_TALLY_NODE", "投票", "开票", "开票稿"),
}


def self_lock_hint(phase: str) -> tuple[str, str] | None:
    """槽位被占且 phase 正停在末节点推出来的那个值时，替换 require_run_slot 的报错。"""
    entry = SELF_LOCK.get({"AWAIT_PK_SPEAK_START": "AWAIT_NEXT_ROUND", "AWAIT_PK_VOTE_START": "AWAIT_VOTE_START"}.get(phase, phase))
    if entry is None:
        return None
    err_code, run_name, node_name, board = entry
    return (
        err_code,
        f"{run_name}运行还没收尾。**最可能的原因是你此刻就在它的最后一个节点"
        f"（{node_name}）里**：那个运行要等你这次激活结束才算完成，槽位才会释放。"
        "所以在那个节点里重试多少次、sleep 多久都不会成功，每试一次只是让这次激活"
        f"更长、整局更卡。**立刻结束激活**，把{board}发出去——那条消息会把你叫醒一次，"
        "下一步是那次激活的事。"
        "如果你确定这次激活不是那个节点（比如是人类说「卡住了」把你叫醒的），"
        f"那就是那个{run_name}运行已经死了、槽位还挂着：如实告诉人类还在等它判死，"
        "结束激活，不要重试。",
    )


def submit_run(
    session_id: str,
    yaml_path: str,
    input_path: str,
    panel_params_path: str,
    panel_tab: dict[str, str],
    bindings: list[str],
) -> dict[str, Any]:
    args = ["collaborate", "run", yaml_path, "--session", session_id]
    for b in bindings:
        args += ["--binding", b]
    args += [
        "--input", "@" + input_path,
        "--panel-component", PANEL_COMPONENT,
        "--panel-params", "@" + panel_params_path,
        "--panel-tab-id", panel_tab["id"],
        "--panel-tab-title", panel_tab["title"],
        "--panel-tab-closable", "false",
    ]
    return query_bcs(*args)


def session_roster(session_id: str, referee_uuid: str) -> tuple[dict[str, Any] | None, list[tuple[str, str]]]:
    """Validate the delivery recipient against the authoritative session roster."""
    data = query_bcs("session", "get", session_id)
    if not data:
        die("SESSION_GET_FAILED", "读不到当前 BCS 会话。停止本次激活，由维护者检查运行环境。")
    if data.get("id", data.get("session_id")) != session_id:
        die("SESSION_MISMATCH", "BCS 返回的会话 ID 与本次投递不一致。停止，不发牌。")
    participants = data.get("participants")
    if not isinstance(participants, list) or not all(isinstance(p, dict) for p in participants):
        die("ROSTER_MISMATCH", "BCS 会话缺少有效 participants。停止，不猜测成员。")
    ids = [p.get("bot_uuid") for p in participants]
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(set(ids)) != len(ids):
        die("ROSTER_MISMATCH", "会话成员 ID 为空或重复。停止，不发牌。")
    managers = [p for p in participants if p.get("actor_kind", "bot") == "bot" and p.get("role") == "manager"]
    if len(managers) != 1 or managers[0]["bot_uuid"] != referee_uuid:
        die("REFEREE_MISMATCH", "本次 GroupContext.recipient 必须精确匹配会话中唯一 manager 的 bot_uuid。停止；不要按名称猜测或 connect 新身份。")
    humans = [p for p in participants if p.get("actor_kind") == "human"]
    if len(humans) > 1:
        die("ROSTER_MISMATCH", "本游戏只支持一名人类玩家。停止，请核对会话成员。")
    human = None if not humans else {
        "actor_id": humans[0]["bot_uuid"],
        "present": humans[0].get("mode") == "present",
    }
    bots = [(str(p.get("bot_name") or p["bot_uuid"]), p["bot_uuid"]) for p in participants
            if p.get("actor_kind", "bot") == "bot" and p.get("role") == "worker"]
    if not bots:
        die("NO_BOTS", "当前会话没有 worker 玩家。停止，请核对会话角色。")
    return human, bots


def load_word_bank(difficulty: str) -> list[tuple[str, str]]:
    path = skill_dir() / "references" / "word-bank" / f"{difficulty}.tsv"
    if not path.exists():
        die("NO_WORD_BANK", f"词库不存在：{path}")
    pairs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == 2 and parts[0] and parts[1]:
            pairs.append((parts[0], parts[1]))
    if not pairs:
        die("EMPTY_WORD_BANK", f"词库是空的：{path}")
    return pairs


def cmd_init(args: argparse.Namespace) -> None:
    referee_uuid = args.referee_uuid
    with locked(args.session):
        if state_path(args.session).exists():
            old = load_state(args.session)
            if old.get("pending_submission") or old.get("current_run"):
                die("RUN_BOUND", "当前会话有已绑定或待查证的运行，不能覆盖。")
            if not args.force:
                die("ALREADY_STARTED", "这一局已经开过了。想重开请加 --force。")

        bots = []
        for item in args.bot:
            if "=" not in item:
                die("BAD_BOT", f"--bot 要写成 名称=UUID，收到的是：{item}")
            name, uuid = item.split("=", 1)
            bots.append((name.strip(), uuid.strip()))
        if not bots:
            die("NO_BOTS", "至少要有一个 Bot 玩家。")

        human, roster = session_roster(args.session, referee_uuid)
        if human is None or not human["present"] or human["actor_id"] != args.human:
            die("ROSTER_MISMATCH", "发牌人类必须是当前会话中已 Present 的人类成员。停止，不发牌。")
        if len(bots) != len(roster) or {uuid for _, uuid in bots} != {uuid for _, uuid in roster}:
            die("ROSTER_MISMATCH", "玩家名单必须与当前 session 的 worker ID 完全一致，且不包含主持人或重复 ID。停止，重新核对 begin。")
        bots = roster
        require_run_slot(args.session, args.group, referee_uuid)

        cfg = dict(DEFAULT_CONFIG)
        cfg["difficulty"] = args.difficulty
        cfg["undercover"] = args.undercover
        cfg["max_rounds"] = args.max_rounds
        cfg["players"] = len(bots) + 1
        if cfg["undercover"] >= cfg["players"]:
            die("BAD_CONFIG", "卧底人数必须小于总人数。")

        rng = random.Random(args.seed) if args.seed is not None else random.SystemRandom()

        civ, und = rng.choice(load_word_bank(args.difficulty))
        if rng.randint(0, 1):
            civ, und = und, civ

        order = [(name, uuid) for name, uuid in bots] + [("你", args.human)]
        rng.shuffle(order)

        seats = []
        for idx, (who, actor_id) in enumerate(order, start=1):
            if actor_id == args.human:
                seats.append(
                    {
                        "seat": idx,
                        "kind": "human",
                        "display": "你",
                        "bot_name": None,
                        "bot_uuid": None,
                        "binding": None,
                        "word": "",
                        "role": "civilian",
                        "alive": True,
                        "eliminated_round": None,
                    }
                )
            else:
                seats.append(
                    {
                        "seat": idx,
                        "kind": "bot",
                        "display": who[2:] if who.startswith("玩家") else who,
                        "bot_name": who,
                        "bot_uuid": actor_id,
                        "binding": f"seat{idx}",
                        "word": "",
                        "role": "civilian",
                        "alive": True,
                        "eliminated_round": None,
                    }
                )

        spy_seats = rng.sample([s["seat"] for s in seats], cfg["undercover"])
        for s in seats:
            spy = s["seat"] in spy_seats
            s["role"] = "undercover" if spy else "civilian"
            s["word"] = und if spy else civ

        state = {
            "version": STATE_VERSION,
            "session_id": args.session,
            "group_id": args.group,
            "human_actor_id": args.human,
            "referee_uuid": referee_uuid,
            "phase": "AWAIT_START",
            "config": cfg,
            "words": {"civilian": civ, "undercover": und},
            "seats": seats,
            "round": 0,
            "rounds": [],
            "pending_ping": None,
            "result": None,
        }
        save_state(state)

    emit(
        {
            "phase": "AWAIT_START",
            "players": cfg["players"],
            "undercover_count": cfg["undercover"],
            "difficulty": cfg["difficulty"],
            "max_rounds": cfg["max_rounds"],
            "seating": [
                {"seat": s["seat"], "player": s["display"], "kind": s["kind"]} for s in seats
            ],
            "human_seat": next(s["seat"] for s in seats if s["kind"] == "human"),
            "human_word": next(s["word"] for s in seats if s["kind"] == "human"),
            "referee_uuid": referee_uuid,
            "next_action": NEXT_ACTION["AWAIT_START"],
            "note": "human_word 是**人类玩家自己**那个词，也是全场唯一一个可以说出口的词——"
            "群聊只有他看得到。发牌时在群里把它念给他（「你是 N 号，你的词是【X】」），"
            "他忘了随时可以用 my-word 再问一次。别的座位的词一个字都不在这里。",
        }
    )


def cmd_status(args: argparse.Namespace) -> None:
    query = cache(query_bcs)  # One result lookup per status. open-* always checks again.
    if not args.session:
        args.session = notice_session(args, query)
        uc_state.CURRENT_SESSION = args.session
    # 「被唤醒第一件事是 status」这条纪律，在 session 刚启动时本来是必然报错的：
    # 那时状态文件还不存在，load_state 直接退 2。第一条指令被规定成一条必然失败
    # 的命令，模型就会转去自己摸索——开局那两次参数写错正是这么来的。
    if not state_path(args.session).exists():
        if is_notice(args):
            emit({"phase": "NO_GAME", "recovery": "ignored", "next_action": MESSAGES["ignored"]})
            return
        emit(
            {
                "phase": "NO_GAME",
                "next_action": "这一局还没开牌。先跑 begin 做开局探测（--group 可以省略）。",
                "command": f'uc begin --session {shlex.quote(args.session)} --referee-uuid "<本次 GroupContext.recipient>"',
            },
            compact=True,
        )
        return
    with locked(args.session):
        state = load_state(args.session)
        reconciled = reconcile(state, args, query)
        recovery = {}
        if is_notice(args) or state.get("pending_submission"):
            recovery = decision(state, args, query)
        elif reconciled:
            recovery = {"recovery": "reconciled", "next_action": MESSAGES["reconciled"]}
        elif state.get("terminal_run") in ("cancelled", "exhausted"):
            outcome = state["terminal_run"]
            recovery = {"recovery": outcome, "next_action": MESSAGES[outcome]}
    ping = state.get("pending_ping")
    brief = {
        "current_run": state.get("current_run"),
        "retry_count": retry_count(state),
        "phase": state["phase"],
        "referee_uuid": state["referee_uuid"],
        "round": f"{state['round']}/{state['config']['max_rounds']}",
        "alive": [f"{s['seat']}号{s['display']}" for s in alive_seats(state)],
        # 只有「有 Bot 出局、要念遗言」才报出来。平票那种为了叫醒裁判而派的
        # 「预备任务」已经不派了：它是一次完整的 bot 激活加两次裁判激活，换回来
        # 的只是一句「我准备好了」，而每一次 bcs_assign_task 都会让 BCS 往裁判自
        # 己的会话里灌一条 [任务状态]，那条灌入会打断裁判当时正在跑的激活。
        # 平票那一轮改成：开票稿回灌把裁判叫醒，它直接 open-round。
        "pending_ping": (ping or {}).get("bot_name") if (ping or {}).get("kind") == "eulogy" else None,
        "next_action": NEXT_ACTION.get(state["phase"], "先跑 status"),
    }
    if ping and ping["kind"] == "eulogy":
        dispatch = brief["ping_dispatch"] = uc_state.ping_dispatch(ping)
        if dispatch == "unconfirmed":
            brief["next_action"] = ("遗言派发结果未知，不重复派发。收到本轮遗言回执时按原流程遮蔽后念稿。"
                                    "否则请维护者核实，或由人类说“继续”跳过。")
        elif dispatch == "sent":
            brief["next_action"] = "遗言已确认派发，不重复派发。等遗言回执，遮蔽后念稿，再开下一轮。"
        elif dispatch == "not-sent":
            brief["next_action"] = "维护者已核实遗言未派发。本轮可重新执行 render-ping 后派一次遗言。"
    if state["phase"] == "FINISHED":
        if state.get("public_result") and not state.get("revealed_at"):
            brief["next_action"] = (
                "终局结果已生成，但尚未确认发布及揭晓。报告发布失败；维护者确认修复后，"
                "核对当前会话，重试 reveal --session；成功后按返回主持稿，再 finish --session。"
            )
        # 一个新会话永远不该看到 FINISHED——它自己的状态文件还不存在，只会是 NO_GAME。
        brief["note"] = (
            "如果你是刚被一个新会话叫醒的，那是认错局了：--session 传的是上一局的 ID。"
            "同一个协作群里每个会话是独立的一局。"
        )
    brief.update(recovery)
    if not args.full:
        emit(brief, compact=True)
        return
    emit(
        {
            **brief,
            "round_no": state["round"],
            "max_rounds": state["config"]["max_rounds"],
            "eliminated": [
                {"seat": s["seat"], "player": s["display"], "round": s["eliminated_round"]}
                for s in state["seats"]
                if not s["alive"]
            ],
            "human_seat": next(s["seat"] for s in state["seats"] if s["kind"] == "human"),
            "pending_ping_detail": {k: v for k, v in ping.items() if k != "dispatch_id"} if ping else None,
            "renders": (current_stage(state).get("renders", {}) if state["rounds"] else {}),
            "result": state["result"],
        }
    )


def record_outputs(args: argparse.Namespace, kind: str) -> None:
    with locked(args.session):
        state = load_state(args.session)
        if pending := state.get("pending_submission"):
            # A fast collect/tally can be the first activation after a lost
            # receipt. Prove the active submission before accepting its output.
            if pending["scope"] != {"round": args.round, "stage": args.stage,
                                     "attempt": args.attempt, "kind": kind}:
                die("STALE_ATTEMPT", "产物不属于待核验的游戏尝试。")
            if not reconcile(state, args, query_bcs):
                die("SUBMISSION_PENDING", MESSAGES["pending"])
        result = set_speeches(state, args) if kind == "speak" else set_votes(state, args)
        commit_outputs(state, query_bcs)
    emit(result)


def cmd_speeches_set(args: argparse.Namespace) -> None:
    record_outputs(args, "speak")


def cmd_votes_set(args: argparse.Namespace) -> None:
    record_outputs(args, "vote")


def cmd_begin(args: argparse.Namespace) -> None:
    """开局前的全部探测一次做完：人类在不在、有哪些 Bot、我自己是谁、init 怎么写。

    这一步以前要模型自己拼三条 jq、还要去猜自己的 UUID，每一条都要一个来回，每个
    来回都会在群里留下一段状态旁白。现在一条命令给完。
    """
    referee_uuid = args.referee_uuid
    human, bots = session_roster(args.session, referee_uuid)

    if human is None:
        emit(
            {
                "human_present": False,
                "reason": "这个会话里还没有人类参与者。",
                "next_action": "说「加入提示」那段，结束激活。人类加入后会发消息过来，届时重跑 begin。",
            },
            compact=True,
        )
        return
    if not human["present"]:
        emit(
            {
                "human_present": False,
                "human_actor_id": human["actor_id"],
                "reason": "人类在会话里但没有加入（mode 不是 present），含用户输入节点的运行会被拒。",
                "next_action": "说「加入提示」那段，结束激活。他加入后会发消息过来，届时重跑 begin。",
            },
            compact=True,
        )
        return

    init_cmd = " ".join(
        [
            "uc init",
            "--referee-uuid", shlex.quote(referee_uuid),
            "--session", shlex.quote(args.session),
            "--group", shlex.quote(args.group),
            "--human", shlex.quote(human["actor_id"]),
        ]
        + [x for name, uuid in bots for x in ("--bot", shlex.quote(f"{name}={uuid}"))]
        + ["--difficulty", args.difficulty, "--undercover", str(args.undercover),
           "--max-rounds", str(args.max_rounds)]
    )
    emit(
        {
            "human_present": True,
            "human_actor_id": human["actor_id"],
            "bots": [name for name, _ in bots],
            "referee_uuid": referee_uuid,
            "init_command": init_cmd,
            "next_action": "说开场白，请人类回一句「开始」。**这一步不 init**——他可能还想先问问规则。",
        },
        compact=True,
    )


def open_run(args: argparse.Namespace, kind: str) -> dict[str, Any]:
    with locked(args.session):
        state = load_state(args.session)
        if not args.retry and (blocked := continuation_blocker(state, args)):
            return {"submitted": False, **blocked}
        if state.get("pending_submission"):
            # Refuse the competing invocation even if it proves the first POST succeeded.
            outcome = "reconciled" if reconcile(state, args, query_bcs) else "pending"
            return {"submitted": False, "recovery": outcome, "next_action": MESSAGES[outcome]}
        if args.retry:
            if RUNNING.get(state["phase"]) != kind:
                if is_notice(args):
                    return {"submitted": False, "recovery": "ignored", "next_action": MESSAGES["ignored"]}
                die("WRONG_PHASE", "本次重开与当前阶段不符。")
            choice = decision(state, args, query_bcs)
            if choice["recovery"] != "retry":
                return {"submitted": False, **choice}
        else:
            allowed = (("AWAIT_START", "AWAIT_NEXT_ROUND", "AWAIT_PK_SPEAK_START") if kind == "speak"
                       else ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"))
            uc_state.require_phase(state, *allowed)
        busy = None if args.retry else self_lock_hint(state["phase"])
        require_run_slot(args.session, state["group_id"], state["referee_uuid"], busy)
        intent, payload = prepare_submission(state, kind, args.retry)

    # Never hold the game lock across the POST. A competing activation must see
    # the durable intent and can only verify it, never issue another POST.
    try:
        result = submit_run(
            args.session, payload["yaml_path"], payload["input_path"],
            payload["panel_params_path"], payload["panel_tab"], payload["bindings"],
        )
    except SubmissionRejected as rejected:
        result = rejected
    return confirm_submission(args, intent, payload, result, query_bcs)


def cmd_open_round(args: argparse.Namespace) -> None:
    emit(open_run(args, "speak"), compact=True)


def cmd_open_vote(args: argparse.Namespace) -> None:
    emit(open_run(args, "vote"), compact=True)


def cmd_render_ping(args: argparse.Namespace) -> None:
    with locked(args.session):
        state = load_state(args.session)
        if blocked := continuation_blocker(state, args):
            emit(blocked)
            return
        ping = state.get("pending_ping") or {}
        if state.get("pending_submission") or uc_state.ping_dispatch(ping) not in ("ready", "not-sent"):
            emit({"recovery": "ignored", "next_action": MESSAGES["ignored"]})
            return
        payload = render_ping(state)
        if payload["kind"] == "eulogy":
            uc_state.require_phase(state, "AWAIT_NEXT_ROUND")
            uc_state.reserve_eulogy(state)
    emit(payload)


def build_public_result(state: dict[str, Any]) -> dict[str, Any]:
    """Called only by reveal after the game has reached FINISHED."""
    winner = state["result"]["winner"]
    title = "平民阵营获胜" if winner == "civilian" else "卧底阵营获胜"
    lines = [f"游戏结束！{title}。", state["result"]["reason"],
             f"词对：平民词「{state['words']['civilian']}」／卧底词「{state['words']['undercover']}」", "全员身份："]
    for seat in sorted(state["seats"], key=lambda item: item["seat"]):
        role = "平民" if seat["role"] == "civilian" else "卧底"
        lines.append(f"{seat['seat']}号 {seat['display']} — {role}（{seat['word']}）")
    for entry in public_vote_history(state):
        phase = "PK 投票" if entry["stage"] == "pk" else "常规投票"
        lines.append(f"第 {entry['round']} 轮 · {phase}")
        lines.extend(f"{v['seatNumber']}号 {v['displayName']}：{v['text']}" for v in entry["votes"])
        lines.append("、".join(f"{c['seatNumber']}号 {c['votes']}票" for c in entry["counts"]) or "零有效票")
    return {
        "kind": "undercover.game-result", "version": 1, "status": "finished",
        **({"stage": "pk"} if is_pk(state) else {}),
        "gameSessionId": state["session_id"], "hostActorId": state["referee_uuid"],
        "round": state["round"], "attempt": current_stage(state)["renders"]["vote"],
        "winner": winner, "reason": state["result"]["reason"], "summary": "\n".join(lines),
    }


def publish_public_result(state: dict[str, Any]) -> None:
    """Caller holds the session lock. Reconcile a lost upload response before retrying."""
    if state.get("result_file_id"):
        return
    result = state["public_result"]
    name = current_stage(state)["result_file"]
    session = state["session_id"]
    offset = 0
    found_file_id = ""
    while True:
        code, out, _ = bcs_cli("--json", "session", "file", "list", "--session", session,
                               "--prefix", name, "--limit", "100", "--offset", str(offset))
        page = last_json(out)
        if code or not isinstance(page, dict) or not isinstance(page.get("items"), list) or not isinstance(page.get("total"), int):
            die("RESULT_PUBLISH_FAILED", "无法核对终局文件；修复后重试原命令。")
        for item in page["items"]:
            if (item.get("file_name") != name or item.get("session_id") != session
                    or str(item.get("status", "")).lower() != "ready"
                    or str(item.get("owner", {}).get("actor_kind", "")).lower() != "bot"
                    or item.get("owner", {}).get("actor_id") != state["referee_uuid"]):
                continue
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "result.json"
                code, _, _ = bcs_cli("--json", "session", "file", "download", "--session", session,
                                      "--file-id", item["file_id"], "--out", str(target))
                try:
                    existing = json.loads(target.read_text(encoding="utf-8")) if code == 0 else None
                except (OSError, ValueError):
                    existing = None
            if existing != result:
                die("RESULT_PUBLISH_FAILED", "已有终局文件无法验证或内容冲突；请维护者排查，不能覆盖。")
            found_file_id = item["file_id"]
        offset += len(page["items"])
        if offset >= page["total"]:
            break
        if not page["items"] or offset >= 1000:
            die("RESULT_PUBLISH_FAILED", "终局文件列表未完整读取，请维护者排查。")
    if found_file_id:
        state["result_file_id"] = found_file_id
        save_state(state)
        return
    if blocked := reveal_blocker(state, query_bcs):
        die("REVEAL_BLOCKED", blocked["next_action"], recovery=blocked["recovery"])
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / name
        target.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        code, out, _ = bcs_cli("--json", "session", "file", "upload", "--session", session,
                               "--path", str(target), "--name", name, "--mime", "application/json")
    uploaded = last_json(out)
    if (code or not isinstance(uploaded, dict) or not uploaded.get("file_id")
            or str(uploaded.get("status", "")).lower() != "ready"
            or uploaded.get("session_id") != session or uploaded.get("file_name") != name
            or str(uploaded.get("owner", {}).get("actor_kind", "")).lower() != "bot"
            or uploaded.get("owner", {}).get("actor_id") != state["referee_uuid"]):
        die("RESULT_PUBLISH_FAILED", "终局文件发布未确认；修复后重试原命令，脚本会核对已上传结果。")
    state["result_file_id"] = uploaded["file_id"]
    save_state(state)


def cmd_publish_result(args: argparse.Namespace) -> None:
    with locked(args.session):
        state = load_state(args.session)
        if state["phase"] != "FINISHED" or not state.get("public_result"):
            die("NOT_REVEALED", "尚未生成公开终局结果，请先执行 reveal。")
        if blocked := reveal_blocker(state, query_bcs):
            emit(blocked)
            return
        publish_public_result(state)
    emit({"ok": True, "published": True, "file_id": state["result_file_id"]})


def cmd_finish(args: argparse.Namespace) -> None:
    with locked(args.session):
        state = load_state(args.session)
        if state["phase"] != "FINISHED":
            die("NOT_FINISHED", "本局还没结束，不能关闭会话。")
        if not state.get("revealed_at"):
            die("NOT_REVEALED", "本局尚未执行 reveal；先按终局步骤公布答案，再 finish。")
        if state.get("public_result"):
            publish_public_result(state)
    # The server accepts repeated completion, including after a lost response.
    # Keep the reveal record intact so closing can be retried independently.
    code, out, err = bcs_cli("--json", "session", "complete", args.session)
    if code != 0 or last_json(out) is None:
        die(
            "FINISH_FAILED",
            f"关闭会话失败（exit={code}）：{(err or out)[:300]}。"
            "本局结果已公布，但尚未确认 BCS 会话关闭。请维护者排障后仅重试 finish --session，勿重复 reveal。",
        )
    emit({"ok": True, "session_id": args.session, "completed": True})


def cmd_reveal(args: argparse.Namespace) -> None:
    # 真相只许公布一次。
    #
    # 这是「认错局」那条故障链上的最后一道闸：主持人在一个新会话里读到上一局的
    # FINISHED，接着 reveal，把上一局的词和身份念进了一个还没发牌的会话。会话解析
    # 那一层已经堵死了这条路，但公布答案是不可撤销的动作，值得再拦一道。
    with locked(args.session):
        state = load_state(args.session)
        if blocked := continuation_blocker(state, args):
            emit(blocked)
            return
        if state["phase"] != "FINISHED":
            die("NOT_FINISHED", "本局还没结束，现在不能公布真相。")
        if state.get("revealed_at"):
            die(
                "ALREADY_REVEALED",
                f"这一局的真相在 {state['revealed_at']} 已经公布过一次了，不会再公布第二次。"
                "如果你是刚被一个新会话叫醒的，那说明认错局了——新的一局要先 begin。"
                "如果终局稿已经发出去了，就别再发一遍。",
            )
        if blocked := reveal_blocker(state, query_bcs):
            emit(blocked)
            return
        if current_stage(state).get("result_file"):
            if not state.get("public_result"):
                state["public_result"] = build_public_result(state)
                save_state(state)
            publish_public_result(state)
            if blocked := reveal_blocker(state, query_bcs):
                emit(blocked)
                return
        state.pop("settled_run", None)
        state["revealed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_state(state)
    emit(
        {
            "winner": state["result"]["winner"],
            "win_reason": state["result"]["reason"],
            "finale_header": "游戏结束！\n" + ("平民胜利！" if state["result"]["winner"] == "civilian" else "卧底胜利！"),
            "words": state["words"],
            "seats": [
                {
                    "seat": s["seat"],
                    "player": s["display"],
                    "role": s["role"],
                    "word": s["word"],
                    "eliminated_round": s["eliminated_round"],
                }
                for s in sorted(state["seats"], key=lambda x: x["seat"])
            ],
            "public_history": public_history(state),
            "vote_history": public_vote_history(state),
            "rounds": [
                {
                    "round": r["round"],
                    "speeches": {k: v["display"] for k, v in r["speeches"].items()},
                    "votes": {k: v["target"] for k, v in r["votes"].items()},
                    "eliminated": r["eliminated"],
                    "tie": r["tie"],
                    **({"pk": {"candidates": r["pk"]["order"], "speeches": {k: v["display"] for k, v in r["pk"]["speeches"].items()},
                               "votes": {k: v["target"] for k, v in r["pk"]["votes"].items()}, "tie": r["pk"]["tie"]}} if r.get("pk") else {}),
                }
                for r in state["rounds"]
            ],
        }
    )


def main() -> None:
    uc_state.CURRENT_SESSION = None
    parser = JsonArgumentParser(description="谁是卧底 · 裁判事实层")
    sub = parser.add_subparsers(dest="command", required=True)

    def with_session(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        # --session / --group 都不是 required：漏了就自己认（见 resolve_session）。
        p.add_argument("--session", default=None)
        return p

    def add_notice(p: argparse.ArgumentParser) -> None:
        p.add_argument("--sender", help="本次投递的发送者 ID")
        p.add_argument("--recipient", help="本次投递的接收者 ID")
        p.add_argument("--run-id", help="私有运行结果中的 run_id")

    p = with_session(sub.add_parser("init", help="开一局：抽词、排座位、抽卧底"))
    p.add_argument("--group", default=None)
    p.add_argument("--human", required=True)
    p.add_argument(
        "--referee-uuid",
        required=True,
        help="本次 BCS GroupContext.recipient 的正式 Bot ID；必须匹配当前 session 的唯一 manager。",
    )
    p.add_argument("--bot", action="append", default=[], metavar="名称=UUID")
    p.add_argument("--difficulty", default="medium", choices=["easy", "medium", "hard"])
    p.add_argument("--undercover", type=int, default=1)
    p.add_argument("--max-rounds", type=int, default=6)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = with_session(sub.add_parser("status", help="当前阶段和下一步"))
    p.add_argument("--full", action="store_true", help="连出局名单、渲染次数、终局结果一起给")
    add_notice(p)
    p.set_defaults(func=cmd_status)

    p = with_session(sub.add_parser("render-speak-run", help="渲染本轮发言协作"))
    p.add_argument(
        "--retry",
        action="store_true",
        help="重开当前这一轮的发言运行（上一次提交的运行失败了）。轮次不推进。",
    )
    p.set_defaults(func=cmd_render_speak_run)

    p = with_session(sub.add_parser("render-vote-run", help="渲染本轮投票协作"))
    p.add_argument(
        "--retry",
        action="store_true",
        help="重开当前这一轮的投票运行（上一次提交的运行失败了）。之前的票作废。",
    )
    p.set_defaults(func=cmd_render_vote_run)

    p = with_session(sub.add_parser("begin", help="开局探测：人类在不在、有哪些 Bot、init 怎么写"))
    p.add_argument("--group", default=None)
    p.add_argument("--referee-uuid", required=True)
    p.add_argument("--difficulty", default="medium", choices=["easy", "medium", "hard"])
    p.add_argument("--undercover", type=int, default=1)
    p.add_argument("--max-rounds", type=int, default=6)
    p.set_defaults(func=cmd_begin)

    p = with_session(sub.add_parser("open-round", help="开一轮发言：查槽位、渲染、提交"))
    p.add_argument("--retry", action="store_true", help="重开当前这一轮的发言运行。轮次不推进。")
    add_notice(p)
    p.set_defaults(func=cmd_open_round)

    p = with_session(sub.add_parser("open-vote", help="开投：查槽位、渲染、提交"))
    p.add_argument("--retry", action="store_true", help="重开当前这一轮的投票运行。之前的票作废。")
    add_notice(p)
    p.set_defaults(func=cmd_open_vote)

    p = with_session(sub.add_parser("render-ping", help="渲染遗言或预备任务"))
    add_notice(p)
    p.set_defaults(func=cmd_render_ping)
    with_session(sub.add_parser("resolve-ping", help="维护者在交互终端核实遗言派发")).set_defaults(func=uc_state.cmd_resolve_ping)
    p = with_session(sub.add_parser("reveal", help="终局公布真相"))
    add_notice(p)
    p.set_defaults(func=cmd_reveal)

    with_session(sub.add_parser("publish-result", help="重试发布已生成的终局结果，不重复揭晓")).set_defaults(func=cmd_publish_result)

    with_session(sub.add_parser("finish", help="公布终局后关闭 BCS 会话；失败修复后可重试")).set_defaults(func=cmd_finish)

    p = with_session(sub.add_parser("speeches-set", help="提交本轮发言：检查、遮蔽、落盘"))
    p.add_argument("--round", type=int, default=None, help="当前节点指令中的主轮号；常规与 PK 均必填")
    p.add_argument("--stage", choices=("regular", "pk"), default="regular")
    p.add_argument("--attempt", type=int, default=None, help="当前节点指令中的运行尝试号；常规与 PK 均必填")
    p.add_argument("--json", required=True, metavar='{"1":"...","3":"..."}')
    p.add_argument("--flag", action="append", default=[], metavar="座位=原因")
    p.set_defaults(func=cmd_speeches_set)

    p = with_session(sub.add_parser("votes-set", help="提交本轮投票：解析、计票、判定"))
    p.add_argument("--round", type=int, default=None, help="当前节点指令中的主轮号；常规与 PK 均必填")
    p.add_argument("--stage", choices=("regular", "pk"), default="regular")
    p.add_argument("--attempt", type=int, default=None, help="当前节点指令中的运行尝试号；常规与 PK 均必填")
    p.add_argument("--json", required=True, metavar='{"1":"...","3":"..."}')
    p.set_defaults(func=cmd_votes_set)

    p = with_session(sub.add_parser("parse-vote", help="单独解析一句投票（调试用）"))
    p.add_argument("--text", required=True)
    p.add_argument("--voter", type=int, default=None)
    p.set_defaults(func=cmd_parse_vote)

    with_session(
        sub.add_parser("my-word", help="人类玩家自己的词（只说给他一个人听）")
    ).set_defaults(func=cmd_my_word)

    p = with_session(sub.add_parser("mask", help="给一句自由文本（遗言）做泄词遮蔽"))
    p.add_argument("--seat", type=int, required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--max-chars", type=int, default=EULOGY_MAX_CHARS)
    p.set_defaults(func=cmd_mask)

    args = parser.parse_args()
    # A stale activation can arrive when a different game is the only live
    # one on disk. Never infer a session for a replay or an attempt's output.
    scoped = args.command in ("speeches-set", "votes-set", "resolve-ping") or (
        args.command in ("open-round", "open-vote") and args.retry
    )
    if (scoped or is_notice(args)) and not (args.session or "").strip():
        if args.command == "status" and is_notice(args):
            args.session = None
            cmd_status(args)
            return
        die("NO_SESSION", "请保留本次节点或已核验重开命令中的 --session。")
    args.session = resolve_session(getattr(args, "session", None), args.command)
    uc_state.CURRENT_SESSION = args.session
    if hasattr(args, "group"):
        args.group = resolve_group(args.group, args.session)
    args.func(args)


if __name__ == "__main__":
    main()
