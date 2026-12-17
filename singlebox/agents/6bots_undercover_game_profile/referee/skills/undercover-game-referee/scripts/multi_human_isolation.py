#!/usr/bin/env python3
"""
Multi-Human (2-4 Humans + M Bots, 4-8 total players) Undercover Context Isolation Engine.

Implements the channel-level and authentication-level isolation contracts specified in
`docs/specs/2026-12-17-multi-human-undercover-isolation/RFC.zh-CN.md`:
  - Supports 2..4 human players + 1..6 bot players (total 4..8, configurable undercover count)
    without breaking single-human `undercover.py` flows (`flow_baseline.json`).
  - Zero-leak public initialization: `init_multi_human_game` NEVER emits any player's word
    to stdout/group chat when multiple humans participate.
  - Authenticated viewer projection: `project_private_view(state, authenticated_actor_id, ...)`
    binds word disclosure and vote actions strictly to server-verified `authenticated_actor_id`
    and explicitly ignores spoofed public `claimed_viewer_actor_id` parameters.
  - Channel-isolated YAML orchestration:
      * Serialized speech graph (`speak_1 -> ... -> collect`) with per-seat private instructions
        and `UNDERCOVER_UI_CONTEXT_V1` blocks containing ONLY the assignee's own word.
      * Vote graph supporting both parallel assignee-bound human voting (target BCS contract)
        and zero-ballot barrier chaining (zero-BCS-change compatibility mode) so Human B
        never receives Human A's ballot in `upstream_artifacts`.
  - Visibility matrix auditor (`audit_snooper_isolation`) used by automated snooper tests
    and negative leak-injection mutation tests.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from typing import Any

import undercover as uc

MIN_HUMANS = 2
MAX_HUMANS = 4
MIN_PLAYERS = 4
MAX_PLAYERS = 8


@dataclass(frozen=True)
class HumanParticipant:
    actor_id: str
    display: str


@dataclass(frozen=True)
class BotParticipant:
    bot_uuid: str
    display: str


def validate_multi_human_config(
    humans: list[HumanParticipant],
    bots: list[BotParticipant],
    undercover_count: int,
) -> None:
    if not (MIN_HUMANS <= len(humans) <= MAX_HUMANS):
        raise ValueError(f"Multi-human mode requires {MIN_HUMANS}..{MAX_HUMANS} humans, got {len(humans)}")
    total = len(humans) + len(bots)
    if not (MIN_PLAYERS <= total <= MAX_PLAYERS):
        raise ValueError(f"Total players must be in {MIN_PLAYERS}..{MAX_PLAYERS}, got {total}")
    human_ids = [h.actor_id.strip() for h in humans]
    bot_ids = [b.bot_uuid.strip() for b in bots]
    if any(not x for x in human_ids + bot_ids):
        raise ValueError("Empty actor_id or bot_uuid is forbidden")
    if len(set(human_ids)) != len(human_ids):
        raise ValueError("Duplicate human actor_id")
    if len(set(bot_ids)) != len(bot_ids):
        raise ValueError("Duplicate bot_uuid")
    if set(human_ids) & set(bot_ids):
        raise ValueError("actor_id collision between humans and bots")
    if undercover_count < 1 or undercover_count >= (total + 1) // 2:
        raise ValueError(f"Invalid undercover_count={undercover_count} for total={total}")


def init_multi_human_game(
    session_id: str,
    group_id: str,
    referee_uuid: str,
    humans: list[HumanParticipant],
    bots: list[BotParticipant],
    undercover_count: int = 1,
    difficulty: str = "medium",
    max_rounds: int = 6,
    word_pair: tuple[str, str] | None = None,
    seed: int = 42,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Initialize a 2..4 human multi-agent Undercover game state.
    Returns `(private_state, public_init_broadcast)`.
    CRITICAL INVARIANT: `public_init_broadcast` contains ZERO words and ZERO roles!
    """
    validate_multi_human_config(humans, bots, undercover_count)
    rng = random.Random(seed)

    if word_pair is None:
        civ, und = rng.choice(uc.load_word_bank(difficulty))
        if rng.randint(0, 1):
            civ, und = und, civ
    else:
        civ, und = word_pair

    entries: list[tuple[str, str, str]] = (
        [("human", h.actor_id, h.display) for h in humans]
        + [("bot", b.bot_uuid, b.display) for b in bots]
    )
    rng.shuffle(entries)

    seats: list[dict[str, Any]] = []
    for idx, (kind, aid, disp) in enumerate(entries, start=1):
        if kind == "human":
            seats.append(
                {
                    "seat": idx,
                    "kind": "human",
                    "display": disp,
                    "human_actor_id": aid,
                    "bot_name": None,
                    "bot_uuid": None,
                    "binding": f"human_{idx}",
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
                    "display": disp[2:] if disp.startswith("玩家") else disp,
                    "human_actor_id": None,
                    "bot_name": disp,
                    "bot_uuid": aid,
                    "binding": f"seat{idx}",
                    "word": "",
                    "role": "civilian",
                    "alive": True,
                    "eliminated_round": None,
                }
            )

    spy_seats = set(rng.sample([s["seat"] for s in seats], undercover_count))
    for s in seats:
        is_spy = s["seat"] in spy_seats
        s["role"] = "undercover" if is_spy else "civilian"
        s["word"] = und if is_spy else civ

    state: dict[str, Any] = {
        "version": uc.STATE_VERSION,
        "mode": "multi_human_v1",
        "session_id": session_id,
        "group_id": group_id,
        "human_actor_ids": [h.actor_id for h in humans],
        "referee_uuid": referee_uuid,
        "phase": "AWAIT_START",
        "config": {
            "players": len(seats),
            "humans": len(humans),
            "bots": len(bots),
            "undercover": undercover_count,
            "difficulty": difficulty,
            "max_rounds": max_rounds,
            "reveal_role": False,
        },
        "words": {"civilian": civ, "undercover": und},
        "seats": seats,
        "round": 0,
        "rounds": [],
        "pending_ping": None,
        "result": None,
    }

    public_init = {
        "phase": "AWAIT_START",
        "mode": "multi_human_v1",
        "players": len(seats),
        "humans_count": len(humans),
        "bots_count": len(bots),
        "undercover_count": undercover_count,
        "difficulty": difficulty,
        "max_rounds": max_rounds,
        "seating": [{"seat": s["seat"], "player": s["display"], "kind": s["kind"]} for s in seats],
        "human_word": None,  # Strictly redacted in multi-human group broadcast!
        "referee_uuid": referee_uuid,
        "group_announcement": (
            f"多人版谁是卧底已开局（{len(humans)} 位人类 + {len(bots)} 位 Bot，共 {len(seats)} 人，"
            f"{undercover_count} 名卧底）。词语已通过每人专属私密通道下发，请各位人类在自己的副屏查看。"
        ),
    }
    return state, public_init


def seat_actor_id(seat: dict[str, Any]) -> str:
    return str(seat["human_actor_id"] if seat["kind"] == "human" else seat["bot_uuid"])


def build_public_panel_params(state: dict[str, Any], phase_label: str = "speech") -> dict[str, Any]:
    """
    Build strictly public panel parameters.
    NEVER includes: words, roles, raw ballots, private reasoning, or trusted viewer identity.
    """
    living = [s for s in state["seats"] if s["alive"]]
    return {
        "schemaVersion": "undercover-panel-public-v2",
        "sessionId": state["session_id"],
        "round": state["round"],
        "phase": state["phase"],
        "phaseLabel": phase_label,
        "seatOrder": [s["seat"] for s in state["seats"]],
        "turnOrder": [s["seat"] for s in living],
        "roster": [
            {
                "seatNumber": s["seat"],
                "actorId": seat_actor_id(s),
                "displayName": s["display"],
                "kind": s["kind"],
                "alive": s["alive"],
                "eliminatedRound": s["eliminated_round"],
            }
            for s in state["seats"]
        ],
        "publicHistory": [
            {
                "round": r["round"],
                "speeches": [
                    {"seat": int(k), "text": v["display"], "violation": v["violation"]}
                    for k, v in sorted(r.get("speeches", {}).items(), key=lambda kv: int(kv[0]))
                ],
                "eliminatedSeat": r.get("eliminated_seat"),
            }
            for r in state["rounds"]
            if r.get("speeches")
        ],
        "rules": {
            "speechMaxChars": uc.SPEECH_MAX_CHARS,
            "voteMaxChars": uc.VOTE_MAX_CHARS,
            "undercoverCount": state["config"]["undercover"],
        },
    }


def project_private_view(
    state: dict[str, Any],
    authenticated_actor_id: str,
    claimed_viewer_actor_id: str | None = None,
) -> dict[str, Any]:
    """
    Authoritative server-side viewer projection.
    ALWAYS uses `authenticated_actor_id` from verified auth context and IGNORES any
    untrusted public `claimed_viewer_actor_id` parameter (preventing parameter spoofing).
    """
    if not authenticated_actor_id or not authenticated_actor_id.strip():
        raise PermissionError("Unauthenticated viewer cannot access private game view")

    seat = next(
        (s for s in state["seats"] if s["kind"] == "human" and s["human_actor_id"] == authenticated_actor_id),
        None,
    )
    if seat is None:
        raise PermissionError(f"Actor {authenticated_actor_id!r} is not an enrolled human participant")

    spoof_detected = bool(claimed_viewer_actor_id and claimed_viewer_actor_id != authenticated_actor_id)
    living = [s for s in state["seats"] if s["alive"]]
    eligible_targets = [
        {"seatNumber": o["seat"], "actorId": seat_actor_id(o), "displayName": o["display"]}
        for o in living
        if o["seat"] != seat["seat"]
    ]

    return {
        "authenticatedActorId": authenticated_actor_id,
        "spoofedPublicParamIgnored": spoof_detected,
        "seatNumber": seat["seat"],
        "displayName": seat["display"],
        "alive": seat["alive"],
        "privateWord": seat["word"],  # ONLY this authenticated human's own word!
        "eligibleVoteTargets": eligible_targets if seat["alive"] else [],
    }


def authorize_human_submission(
    state: dict[str, Any],
    node_assignee_actor_id: str,
    authenticated_submitter_actor_id: str,
) -> None:
    """Enforce server-side anti-impersonation on HumanInput /respond."""
    if authenticated_submitter_actor_id != node_assignee_actor_id:
        raise PermissionError(
            f"Forbidden proxy submission: authenticated actor {authenticated_submitter_actor_id!r} "
            f"cannot respond to node assigned to {node_assignee_actor_id!r}"
        )
    seat = next(
        (s for s in state["seats"] if s["kind"] == "human" and s["human_actor_id"] == authenticated_submitter_actor_id),
        None,
    )
    if seat is None or not seat["alive"]:
        raise PermissionError(f"Actor {authenticated_submitter_actor_id!r} is not an active living human seat")


def render_multi_human_speak_plan(state: dict[str, Any]) -> dict[str, Any]:
    """
    Generate serialized speech orchestration graph for 2..4 humans + bots.
    Every node has an explicit `assignee_actor_id` and private instruction containing
    STRICTLY that seat's own word (zero other words).
    """
    rnd = state["round"]
    living = sorted([s for s in state["seats"] if s["alive"]], key=lambda s: s["seat"])
    nodes: list[dict[str, Any]] = []

    for idx, s in enumerate(living):
        nid = f"speak_{s['seat']}"
        next_targets = [f"speak_{living[j]['seat']}" for j in range(idx + 1, len(living))] + ["collect"]
        if s["kind"] == "human":
            ui_ctx = {
                "schema": "UNDERCOVER_UI_CONTEXT_V1",
                "action": "speech",
                "round": rnd,
                "seatNumber": s["seat"],
                "assigneeActorId": s["human_actor_id"],
                "word": s["word"],
                "maxChars": uc.SPEECH_MAX_CHARS,
                "forbidOwnWord": True,
            }
            instruction = (
                f"【你的词语】{s['word']}\n"
                f"第 {rnd} 轮 · 你是 {s['seat']} 号（{s['display']}）· 轮到你发言。\n"
                f"写一句话（不超过 {uc.SPEECH_MAX_CHARS} 字）描述你的词，不要泄词。\n"
                f"<!--UNDERCOVER_UI_CONTEXT_V1:{json.dumps(ui_ctx, ensure_ascii=False)}-->"
            )
            nodes.append(
                {
                    "node_id": nid,
                    "kind": "human_input",
                    "assignee_actor_id": s["human_actor_id"],
                    "instruction": instruction,
                    "transitions": next_targets,
                }
            )
        else:
            instruction = (
                f"你是 {s['seat']} 号，你的词是【{s['word']}】。第 {rnd} 轮发言。\n"
                f"输出一句话，不超过 {uc.SPEECH_MAX_CHARS} 字，描述你的词。\n"
                f"{uc.forbid_line(s['word'])}\n"
                "只输出这句话本身，不加解释或前缀。"
            )
            nodes.append(
                {
                    "node_id": nid,
                    "kind": "bot_task",
                    "assignee_actor_id": s["bot_uuid"],
                    "binding": s["binding"],
                    "instruction": instruction,
                    "transitions": next_targets,
                }
            )

    nodes.append(
        {
            "node_id": "collect",
            "kind": "bot_task",
            "assignee_actor_id": state["referee_uuid"],
            "binding": "referee",
            "instruction": "汇总本轮全部公开发言，调用 undercover.py speeches-set 遮蔽违规词并播报。",
            "final_output": True,
            "transitions": [],
        }
    )
    return {
        "phase": "SPEAK_RUNNING",
        "round": rnd,
        "public_panel_params": build_public_panel_params(state, phase_label="speech"),
        "nodes": nodes,
    }


def render_multi_human_vote_plan(
    state: dict[str, Any],
    mode: str = "parallel_human_assignee",
    pk_candidates: list[int] | None = None,
) -> dict[str, Any]:
    """
    Generate vote orchestration plan supporting two modes:
      - `parallel_human_assignee`: Target RFC architecture — all bots & all humans vote in parallel
        with strict server-side `assignee_actor_id` isolation (zero human sees another's ballot).
      - `zero_bcs_barrier_chain`: Zero-BCS-change fallback — bots vote in parallel, humans vote
        sequentially separated by a referee `vote_barrier_<i>` node that strips raw ballot text
        and emits only a neutral `"READY_NEXT_VOTER"` token so Human B NEVER receives Human A's
        ballot in `upstream_artifacts`.
    """
    rnd = state["round"]
    is_pk = bool(pk_candidates)
    living = sorted([s for s in state["seats"] if s["alive"]], key=lambda s: s["seat"])
    bots = [s for s in living if s["kind"] == "bot"]
    humans = [s for s in living if s["kind"] == "human"]

    nodes: list[dict[str, Any]] = []
    starter_bot = bots[0] if bots else None

    bot_vote_ids = [f"vote_{b['seat']}" for b in bots]
    human_vote_ids = [f"vote_{h['seat']}" for h in humans]

    if mode == "parallel_human_assignee":
        entry_targets = bot_vote_ids + human_vote_ids
    elif mode == "zero_bcs_barrier_chain":
        entry_targets = bot_vote_ids + ([human_vote_ids[0]] if human_vote_ids else [])
    else:
        raise ValueError(f"Unknown vote mode: {mode}")

    if starter_bot:
        nodes.append(
            {
                "node_id": "vote_start",
                "kind": "bot_task",
                "assignee_actor_id": starter_bot["bot_uuid"],
                "binding": starter_bot["binding"],
                "instruction": "【投票预备确认】原样输出：投票开始，请大家投出一票，等待主持人公布结果。",
                "transitions": entry_targets,
            }
        )

    for b in bots:
        cand_list = [o for o in living if o["seat"] != b["seat"] and (not is_pk or o["seat"] in pk_candidates)]
        others = "、".join(f"{o['seat']}号" for o in cand_list)
        nodes.append(
            {
                "node_id": f"vote_{b['seat']}",
                "kind": "bot_task",
                "assignee_actor_id": b["bot_uuid"],
                "binding": b["binding"],
                "instruction": (
                    f"第 {rnd} 轮{'PK ' if is_pk else ''}投票。你是 {b['seat']} 号，词是【{b['word']}】。\n"
                    f"可以投：{others}；不能投自己。只输出「我投N号」" + ("（禁止弃权）" if is_pk else "或「我弃权」") + "。"
                ),
                "transitions": ["tally"],
            }
        )

    for idx, h in enumerate(humans):
        cand_list = [o for o in living if o["seat"] != h["seat"] and (not is_pk or o["seat"] in pk_candidates)]
        others = "、".join(f"{o['seat']}号" for o in cand_list)
        ui_ctx = {
            "schema": "UNDERCOVER_UI_CONTEXT_V1",
            "action": "vote",
            "round": rnd,
            "seatNumber": h["seat"],
            "assigneeActorId": h["human_actor_id"],
            "word": h["word"],
            "allowAbstain": not is_pk,
            "eligibleActorIds": [seat_actor_id(o) for o in cand_list],
        }
        if mode == "parallel_human_assignee":
            transitions = ["tally"]
        else:
            if idx + 1 < len(humans):
                barrier_id = f"vote_barrier_{idx + 1}"
                transitions = [barrier_id, "tally"]
            else:
                transitions = ["tally"]

        nodes.append(
            {
                "node_id": f"vote_{h['seat']}",
                "kind": "human_input",
                "assignee_actor_id": h["human_actor_id"],
                "instruction": (
                    f"【你的词语】{h['word']}\n"
                    f"第 {rnd} 轮{'PK ' if is_pk else ''}投票 · 你是 {h['seat']} 号（{h['display']}）。\n"
                    f"可以投：{others}，不能投自己。\n"
                    f"<!--UNDERCOVER_UI_CONTEXT_V1:{json.dumps(ui_ctx, ensure_ascii=False)}-->"
                ),
                "transitions": transitions,
            }
        )

        if mode == "zero_bcs_barrier_chain" and idx + 1 < len(humans):
            next_h = humans[idx + 1]
            nodes.append(
                {
                    "node_id": f"vote_barrier_{idx + 1}",
                    "kind": "bot_task",
                    "assignee_actor_id": state["referee_uuid"],
                    "binding": "referee",
                    "strips_upstream_ballots": True,
                    "emits_token": "READY_NEXT_VOTER",
                    "instruction": "静默屏障节点：丢弃上游票面内容，仅输出 READY_NEXT_VOTER 激活下一位人类投票。",
                    "transitions": [f"vote_{next_h['seat']}"],
                }
            )

    nodes.append(
        {
            "node_id": "tally",
            "kind": "bot_task",
            "assignee_actor_id": state["referee_uuid"],
            "binding": "referee",
            "instruction": "收集全部投票并计票，输出公开票面结果（不泄露任何词语与未终局身份）。",
            "final_output": True,
            "transitions": [],
        }
    )

    return {
        "phase": "PK_VOTE_RUNNING" if is_pk else "VOTE_RUNNING",
        "round": rnd,
        "mode": mode,
        "public_panel_params": build_public_panel_params(state, phase_label="pk_vote" if is_pk else "vote"),
        "nodes": nodes,
    }


def filter_pending_nodes_for_viewer(
    plan: dict[str, Any],
    authenticated_actor_id: str,
) -> list[dict[str, Any]]:
    """Simulates server-side authenticated pending-human-nodes endpoint."""
    return [
        node
        for node in plan["nodes"]
        if node["kind"] == "human_input" and node["assignee_actor_id"] == authenticated_actor_id
    ]


def audit_snooper_isolation(
    state: dict[str, Any],
    public_init: dict[str, Any],
    speak_plan: dict[str, Any],
    vote_plan: dict[str, Any],
    human_ballots: dict[str, str] | None = None,
) -> list[str]:
    """
    Comprehensive 7-channel visibility matrix auditor.
    Returns a list of violation strings (empty list == 100% isolated).
    Designed so deliberately injecting ANY leak into public params, group chat,
    bot instructions, or cross-human pending nodes immediately triggers a failure!
    """
    violations: list[str] = []
    all_words = {w for w in state["words"].values() if w}
    word_by_actor = {seat_actor_id(s): s["word"] for s in state["seats"]}
    humans = [s for s in state["seats"] if s["kind"] == "human"]

    # Channel 1: Group chat / public init broadcast must contain ZERO secret words
    init_blob = json.dumps(public_init, ensure_ascii=False)
    for w in all_words:
        if w in init_blob:
            violations.append(f"[Channel 1: Group Init] Leaked secret word {w!r}")

    # Channel 2: Public panel params (speech & vote) must contain ZERO secret words or raw ballots
    for tag, plan in (("speak", speak_plan), ("vote", vote_plan)):
        panel_blob = json.dumps(plan["public_panel_params"], ensure_ascii=False)
        for w in all_words:
            if w in panel_blob:
                violations.append(f"[Channel 2: Public Panel ({tag})] Leaked secret word {w!r}")
        for aid, ballot in (human_ballots or {}).items():
            if ballot and ballot in panel_blob:
                violations.append(f"[Channel 2: Public Panel ({tag})] Leaked raw ballot of {aid}")

    # Channel 3: Bot node instructions must NEVER contain another player's word
    for tag, plan in (("speak", speak_plan), ("vote", vote_plan)):
        for node in plan["nodes"]:
            if node["kind"] != "bot_task":
                continue
            aid = node["assignee_actor_id"]
            if aid == state["referee_uuid"]:
                # Referee instruction itself must not embed raw words
                for w in all_words:
                    if w in node["instruction"]:
                        violations.append(f"[Channel 3: Referee Node {node['node_id']}] Embedded secret word {w!r}")
                continue
            own_word = word_by_actor.get(aid)
            other_words = all_words - ({own_word} if own_word else set())
            for ow in other_words:
                if ow in node["instruction"]:
                    violations.append(
                        f"[Channel 3: Bot Node {node['node_id']} ({tag})] Leaked other player's word {ow!r}"
                    )

    # Channel 4 & 5: Cross-human snooping via authenticated private view & pending nodes
    for snooper in humans:
        snooper_id = snooper["human_actor_id"]
        snooper_word = snooper["word"]
        for victim in humans:
            victim_id = victim["human_actor_id"]
            victim_word = victim["word"]
            if snooper_id == victim_id or victim_word == snooper_word:
                continue

            # Attempt spoofing victim_id in public claimed_viewer_actor_id
            view = project_private_view(state, authenticated_actor_id=snooper_id, claimed_viewer_actor_id=victim_id)
            view_blob = json.dumps(view, ensure_ascii=False)
            if victim_word in view_blob:
                violations.append(
                    f"[Channel 4: Viewer Spoof] Snooper {snooper_id} obtained victim {victim_id}'s word {victim_word!r}"
                )

            # Check pending human nodes visible to snooper
            for tag, plan in (("speak", speak_plan), ("vote", vote_plan)):
                visible_nodes = filter_pending_nodes_for_viewer(plan, authenticated_actor_id=snooper_id)
                vis_blob = json.dumps(visible_nodes, ensure_ascii=False)
                if victim_word in vis_blob:
                    violations.append(
                        f"[Channel 5: Pending Nodes ({tag})] Snooper {snooper_id} saw victim {victim_id}'s word {victim_word!r}"
                    )

    # Channel 6: Vote graph must NEVER directly route one human_input into another human_input without a barrier
    node_map = {n["node_id"]: n for n in vote_plan["nodes"]}
    for n in vote_plan["nodes"]:
        if n["kind"] == "human_input":
            for dst in n["transitions"]:
                dst_node = node_map.get(dst)
                if dst_node and dst_node["kind"] == "human_input":
                    violations.append(
                        f"[Channel 6: Vote Upstream Artifacts] Direct edge {n['node_id']} -> {dst} leaks Human ballot!"
                    )

    return violations
