"""Prepare, verify and reconcile referee submissions for one game session."""
from __future__ import annotations

import argparse
import copy
import re
import shlex
import uuid
from collections.abc import Callable
from typing import Any

from uc_state import (
    SPEECH_MAX_CHARS, SUBMITTED_NEXT_ACTION, alive_seats, current_round, current_stage,
    die, emit, is_pk, load_state, locked, require_phase, run_scope, save_state,
)
from uc_rules import bluntness_n, public_history, public_vote_history
from uc_graph import (
    opening_announcement, panel_tab_metadata, public_panel_projection, render_speak_yaml,
    render_vote_yaml, result_file, run_command, write_run_files,
)

Query = Callable[..., dict[str, Any]]


class SubmissionRejected(Exception):
    """An exec failure (no ID) or a structured pre-creation rejection from BCS."""

    def __init__(self, submission_id: str | None = None):
        super().__init__()
        self.submission_id = submission_id


MAX_RETRIES = 2
RESULT_SENDER = "bcs_state_machine"
RUNNING = {
    "SPEAK_RUNNING": "speak", "PK_SPEAK_RUNNING": "speak",
    "VOTE_RUNNING": "vote", "PK_VOTE_RUNNING": "vote",
}


def retry_count(state: dict[str, Any]) -> int:
    """Count only committed extra attempts across both halves of this round."""
    if not state["rounds"]:
        return 0
    rnd = current_round(state)
    return sum(max(0, n - 1) for stage in (rnd, rnd.get("pk") or {})
               for n in stage.get("renders", {}).values())


def _advance(state: dict[str, Any], kind: str, retry: bool) -> dict[str, Any]:
    """Compute a candidate without persisting it. Replay the same transition on receipt."""
    if retry:
        require_phase(state, *(phase for phase, name in RUNNING.items() if name == kind))
        stage = current_stage(state)
        if kind == "speak" and stage["speeches"]:
            die("ALREADY_SPOKEN", "发言已经汇总，不能重开。")
        if kind == "vote" and (stage["votes"] or stage.get("tallied")):
            die("ALREADY_TALLIED", "投票已经汇总，不能重开。")
        if retry_count(state) >= MAX_RETRIES:
            die("RETRY_EXHAUSTED", "本轮已重开两次，停止重开。")
    elif kind == "vote":
        require_phase(state, "AWAIT_VOTE_START", "AWAIT_PK_VOTE_START")
    elif state["phase"] != "AWAIT_PK_SPEAK_START":
        require_phase(state, "AWAIT_START", "AWAIT_NEXT_ROUND")
        state["round"] += 1
        state["pending_ping"] = None
        state["rounds"].append({
            "round": state["round"], "order": sorted(s["seat"] for s in alive_seats(state)),
            "speeches": {}, "votes": {}, "counts": {}, "eliminated": None, "tie": False,
            "renders": {},
        })
    state["phase"] = ("PK_" if is_pk(state) else "") + kind.upper() + "_RUNNING"
    state.pop("settled_run", None)
    renders = current_stage(state).setdefault("renders", {})
    renders[kind] = renders.get(kind, 0) + 1
    if kind == "vote":
        current_stage(state)["result_file"] = result_file(state, renders[kind])
    return run_scope(state, kind)


def _render(state: dict[str, Any], kind: str, submission_id: str) -> dict[str, Any]:
    attempt = current_stage(state)["renders"][kind]
    pk = is_pk(state)
    living = sorted(alive_seats(state), key=lambda s: s["seat"])
    announcement = opening_announcement(state, kind, attempt)
    run_input = {
        "opening": announcement, "game": "谁是卧底", "round": state["round"],
        "alive": [f"{s['seat']}号 {s['display']}" for s in living], "history": public_history(state),
        "submission_id": submission_id,
    }
    if vote_history := public_vote_history(state):
        run_input["voteHistory"] = vote_history
    if kind == "speak":
        yaml_text, bindings = render_speak_yaml(state)
        run_input["rule"] = (
            f"用一句话（不超过{SPEECH_MAX_CHARS}字）描述你的词语，不得说出词本身，也不得拆开说；"
            f"本轮的描述要钝到至少还能套在 {bluntness_n(state['round'])} 样别的东西上"
        )
        if pk:
            run_input["rule"] += "；本次是 PK，可基于公开发言和已公布票面辩解，不暴露私有信息"
    else:
        yaml_text, bindings = render_vote_yaml(state)
        run_input["phase"] = "PK 投票" if pk else "投票"
        run_input["rule"] = "只根据所有人历史全部发言，投出你认为词语和大家不一样的人；不能投自己；只交票号，不写理由"
        if pk:
            run_input["rule"] += "；仅投本次 PK 玩家，禁止弃权"
    panel_params = public_panel_projection(state, kind, attempt)
    panel_tab = panel_tab_metadata(state, kind, attempt)
    name = ("pk-" if pk else "") + f"{kind}-r{state['round']}"
    if attempt > 1:
        name += f"-retry{attempt - 1}"
    yaml_path, input_path, panel_params_path = write_run_files(
        state["session_id"], name, yaml_text, run_input, panel_params,
    )
    return {
        "phase": state["phase"], "round": state["round"], "attempt": attempt,
        **({"announcement": announcement} if kind == "speak" else {}),
        "yaml_path": yaml_path, "input_path": input_path, "panel_params_path": panel_params_path,
        "panel_tab": panel_tab, "bindings": bindings,
        "binding_args": " ".join(f'--binding "{b}"' for b in bindings),
        "run_command": run_command(state["session_id"], yaml_path, input_path, panel_params_path, panel_tab, bindings),
    }


def _render_only(session_id: str, kind: str, retry: bool) -> dict[str, Any]:
    """Allow standalone graph simulations without overwriting a live BCS attempt."""
    with locked(session_id):
        state = load_state(session_id)
        if state.get("current_run") or state.get("pending_submission"):
            die("RUN_BOUND", "无法用测试渲染覆盖已提交或待查证的运行。")
        _advance(state, kind, retry)
        payload = _render(state, kind, str(uuid.uuid4()))
        save_state(state)
        return payload


def prepare_speak_run(session_id: str, retry: bool) -> dict[str, Any]:
    return _render_only(session_id, "speak", retry)


def prepare_vote_run(session_id: str, retry: bool) -> dict[str, Any]:
    return _render_only(session_id, "vote", retry)


def cmd_render_speak_run(args: argparse.Namespace) -> None:
    payload = prepare_speak_run(args.session, args.retry)
    payload.pop("bindings")
    payload["note"] = "YAML 里含词语，不要读它、不要贴它。仅供测试。"
    emit(payload, compact=True)


def cmd_render_vote_run(args: argparse.Namespace) -> None:
    payload = prepare_vote_run(args.session, args.retry)
    payload.pop("bindings")
    payload["note"] = "YAML 里含词语，不要读它、不要贴它。仅供测试。"
    emit(payload, compact=True)


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}", value))


def is_notice(args: argparse.Namespace) -> bool:
    return any(getattr(args, field, None) is not None for field in ("sender", "recipient", "run_id"))


def _has_source(args: argparse.Namespace) -> bool:
    # The activation supplies sender/recipient independently of the message text.
    # Neither is proof of failure. Only the creator-authenticated BCS query is.
    # Singlebox can register a Unicode Bot ID. Keep Run and session IDs ASCII.
    recipient = getattr(args, "recipient", None)
    return (getattr(args, "sender", None) == RESULT_SENDER
            and isinstance(recipient, str) and bool(re.fullmatch(r"\w[\w.:-]{0,199}", recipient))
            and _identifier(getattr(args, "run_id", None)))


def _valid_source(state: dict[str, Any], args: argparse.Namespace) -> bool:
    return _has_source(args) and args.recipient == state["referee_uuid"]


def notice_session(args: argparse.Namespace, query: Query) -> str:
    """Text-only delivery headers may omit the canonical BCS session ID.

    Reject untrusted senders before any lookup. Only the creator-authenticated
    result may supply the session. Never search local games or infer the session
    from the group, environment or last activation.
    """
    if not _has_source(args):
        die("INVALID_SOURCE", "缺少可信发送者、接收者或运行 ID，忽略通知。")
    summary = query("collaborate", "query", "--run", args.run_id, "--result")
    session = summary.get("session_id")
    if (summary.get("run_id") != args.run_id or summary.get("creator_bot_id") != args.recipient
            or not _identifier(session) or not _identifier(summary.get("group_id"))
            or summary.get("status") not in ("failed", "aborted")):
        die("UNVERIFIED_RESULT", "BCS 无法核实本次投递的接收者和会话，停止。")
    return session


def _same_session(state: dict[str, Any], data: dict[str, Any], owner: str) -> bool:
    return (data.get("session_id") == state["session_id"]
            and data.get("group_id") == state["group_id"]
            and data.get(owner) == state["referee_uuid"])


def _active_final_node(state: dict[str, Any], run: dict[str, Any], query: Query) -> bool:
    # A node can fail before its Run is closed. This graph has a single
    # zero-based BCS attempt per node. A game retry creates a new Run.
    permission = query("collaborate", "permission", "--session", state["session_id"])
    node = permission.get("active_creator_node")
    expected = {"speak": "collect", "vote": "tally"}.get(run.get("kind"))
    return bool(_same_session(state, permission, "caller_bot_id")
                and permission.get("allowed") is False
                and permission.get("reason_code") == "state_machine_run_active"
                and _identifier(run.get("run_id"))
                and permission.get("active_run_id") == run["run_id"]
                and expected and isinstance(node, dict) and node.get("node_id") == expected
                and type(node.get("attempt")) is int and node["attempt"] == 0)


def commit_outputs(state: dict[str, Any], query: Query) -> None:
    """The rules have computed the result in memory. Check BCS before persisting it."""
    if run := state.get("current_run"):
        if not _active_final_node(state, run, query):
            die("STALE_ATTEMPT", "无法确认本次运行仍在进行，未写入产物。停止旧节点。"
                "仅当最新投递是 BCS 头确认来自 bcs_state_machine 的 [State Machine Run Result] 时，"
                "立即按私有运行结果规则执行 status 核验，无需人类催办。否则停止。")
        # The final node still owes BCS a reply. Preserve its original scope
        # even when a regular ballot has already created the PK stage.
        state["settled_run"] = {**run, "phase": state["phase"]}
        if submission := state.pop("current_submission_id", None):
            state["settled_run"]["submission_id"] = submission
        del state["current_run"]
    save_state(state)


def _continuation(state: dict[str, Any], run_id: str, *, allow_staged_reveal: bool = False) -> str:
    """Match the one settled phase whose normal echo might never arrive."""
    run = state.get("settled_run")
    if (not run or run["run_id"] != run_id or run["phase"] != state["phase"]
            or state.get("current_run") or state.get("pending_submission") or state.get("terminal_run")
            or not state["rounds"] or run["round"] != state["round"] or run_id in state.get("processed_runs", {})):
        return ""
    rnd = current_round(state)
    phase = state["phase"]
    pk = is_pk(state) and phase != "AWAIT_PK_SPEAK_START"
    stage = rnd["pk"] if pk else rnd
    if (rnd["round"] != run["round"] or run["stage"] != ("pk" if pk else "regular")
            or stage["renders"].get(run["kind"]) != run["attempt"]):
        return ""
    if run["kind"] == "speak" and stage["speeches"] and phase in ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"):
        return "open-vote"
    if run["kind"] != "vote" or not stage.get("tallied"):
        return ""
    if phase == "AWAIT_NEXT_ROUND" and (state.get("pending_ping") or {}).get("kind") == "eulogy":
        return "render-ping"
    if phase in ("AWAIT_PK_SPEAK_START", "AWAIT_NEXT_ROUND"):
        return "open-round"
    if phase == "FINISHED" and not state.get("revealed_at") and (allow_staged_reveal or not state.get("public_result")):
        return "reveal"
    return ""


def _matches_current(state: dict[str, Any], run_id: str) -> bool:
    active = state.get("current_run")
    kind = RUNNING.get(state["phase"])
    if (not kind or not active or not state["rounds"] or not _identifier(run_id)
            or run_id in state.get("processed_runs", {})):
        return False
    stage = current_stage(state)
    if (kind == "speak" and stage["speeches"]) or (kind == "vote" and (stage["votes"] or stage.get("tallied"))):
        return False
    return (current_round(state)["round"] == state["round"]
            and (active.get("stage") == "pk") == state["phase"].startswith("PK_")
            and kind in stage.get("renders", {})
            and active == {"run_id": run_id, **run_scope(state, kind)})


def _terminal_decision(state: dict[str, Any], run_id: str, query: Query, continuation: str,
                       *, recheck: bool = False) -> str:
    if continuation:
        run = state["settled_run"]
        if run.get("continuation") and not recheck:
            return "ignored"
    elif _matches_current(state, run_id):
        run = state["current_run"]
    else:
        return "ignored"
    summary = query("collaborate", "query", "--run", run_id, "--result")
    if continuation and summary.get("error") == "not_found":
        # A successful Run has no private terminal checkpoint.
        return "ignored"
    if not _same_session(state, summary, "creator_bot_id") or summary.get("run_id") != run_id:
        return "unverified"
    if summary.get("status") == "aborted" and summary.get("reason") == "user_aborted":
        return "cancelled"
    reason = summary.get("reason")
    label = "发言" if run["kind"] == "speak" else "投票"
    name = f"谁是卧底 第{run['round']}轮 " + ("PK " if run["stage"] == "pk" else "") + label
    if summary.get("workflow") != name and not (reason == "startup_failed" and summary.get("workflow") == "unknown"):
        return "unverified"
    if summary.get("status") != "failed" or reason not in (
        "node_failed", "human_timeout", "startup_failed", "publication_failed",
    ):
        return "unverified"
    if continuation:
        final = "collect" if run["kind"] == "speak" else "tally"
        completed = summary.get("completed_nodes")
        if ((reason == "node_failed" and summary.get("node_id") == final)
                or (reason == "publication_failed" and isinstance(completed, list) and final in completed)):
            return "continue"
        return "unverified"
    # summary.attempt is a node attempt. Only this game's confirmed renders
    # count against the budget, including retries before PK started.
    return "exhausted" if retry_count(state) >= MAX_RETRIES else "retry"


MESSAGES = {
    "ignored": "忽略非本次运行的结果，结束激活。",
    "cancelled": "本次运行已主动取消，只通知，不重开。",
    "unverified": "无法核实原创建者和失败终态，请维护者诊断，不重开。",
    "pending": "有一笔提交尚未确认，只能用 status 查证，禁止重复提交。",
    "exhausted": "本轮常规与 PK 合计已重开两次，停止重开，请新建会话。",
    "reconciled": "已核对提交回执，结束激活，不重复提交。",
}


def _completed_submission(state: dict[str, Any], run: dict[str, Any], query: Query) -> bool:
    submission = run.get("submission_id")
    if not submission:
        return False
    receipt = query("collaborate", "query", "--run", run["run_id"], "--submission-id", submission).get("run")
    return (isinstance(receipt, dict) and _same_session(state, receipt, "created_by")
            and receipt.get("run_id") == run["run_id"] and receipt.get("completed") is True)


def settled_blocker(state: dict[str, Any], query: Query) -> dict[str, str]:
    """An ordinary wake-up can race a cancellation after collect or tally saved locally."""
    run = state.get("settled_run")
    if not run or run.get("continuation") or _completed_submission(state, run, query):
        return {}
    command = _continuation(state, run["run_id"])
    if command and _terminal_decision(state, run["run_id"], query, command) == "cancelled":
        state["terminal_run"] = "cancelled"
        save_state(state)
        return {"recovery": "cancelled", "next_action": MESSAGES["cancelled"]}
    return {"recovery": "unverified", "next_action": "尚未核实上一阶段完成，停止推进。请按私有运行结果核验。"}


def reveal_blocker(state: dict[str, Any], query: Query) -> dict[str, str]:
    """A local win can precede cancellation, the terminal notice and the tally reply."""
    if state.get("terminal_run") == "cancelled":
        return {"recovery": "cancelled", "next_action": MESSAGES["cancelled"]}
    run = state.get("settled_run")
    if not run:  # Standalone simulation has no BCS binding.
        return {}
    unverified = {"recovery": "unverified", "next_action": "无法核实终局投票运行，不发布、不揭晓。请维护者核对。"}
    run_id = run["run_id"]
    if _continuation(state, run_id, allow_staged_reveal=True) != "reveal":
        return unverified
    if _active_final_node(state, run, query):
        return {}
    outcome = _terminal_decision(state, run_id, query, "reveal", recheck=True)
    if outcome == "cancelled":
        state["terminal_run"] = outcome
        save_state(state)
        return {"recovery": outcome, "next_action": MESSAGES[outcome]}
    # A staged upload was authorized before the tally failed. It may be
    # resumed explicitly, but its late notice must not launch a second reveal.
    if outcome == "continue" and (run.get("continuation") == "reveal" or state.get("public_result")):
        return {}
    # A missing failure result can also mean missing evidence. Only the
    # creator's exact original submission can prove successful completion.
    if outcome == "ignored" and _completed_submission(state, run, query):
        return {}
    return unverified


def continuation_blocker(state: dict[str, Any], args: argparse.Namespace) -> dict[str, str]:
    """Only the action issued by status can consume a private wake-up."""
    if is_notice(args) and not (
        _valid_source(state, args)
        and state.get("settled_run", {}).get("continuation") == args.command
        and _continuation(state, args.run_id) == args.command
    ):
        return {"recovery": "ignored", "next_action": MESSAGES["ignored"]}
    if state.get("terminal_run") == "cancelled":
        return {"recovery": "cancelled", "next_action": MESSAGES["cancelled"]}
    return {}


def decision(state: dict[str, Any], args: argparse.Namespace, query: Query) -> dict[str, Any]:
    """Called under the game lock for both status and retry, never trusts status alone."""
    current = state.get("current_run", {})
    notice = is_notice(args)
    command = ""
    if notice and not _valid_source(state, args):
        outcome = "ignored"
    elif state.get("pending_submission"):
        outcome = "pending"
    else:
        run_id = args.run_id if notice else current.get("run_id", "")
        command = _continuation(state, run_id) if notice else ""
        outcome = _terminal_decision(state, run_id, query, command)
        if outcome == "continue":
            state["settled_run"]["continuation"] = command
            save_state(state)
        elif outcome in ("retry", "cancelled", "exhausted") and not state.get("terminal_run"):
            # A late collect/tally can race the interval between status and retry.
            state["terminal_run"] = outcome
            save_state(state)
    if outcome == "retry":
        command = "open-round" if current["kind"] == "speak" else "open-vote"
    if outcome in ("retry", "continue"):
        argv = ["python3", "skills/undercover-game-referee/scripts/undercover.py",
                command, "--session", state["session_id"]]
        if outcome == "retry":
            argv.append("--retry")
        if notice:
            argv += ["--sender", args.sender, "--recipient", args.recipient, "--run-id", args.run_id]
        return {"recovery": outcome, "next_action": shlex.join(argv)}
    result = {"recovery": outcome, "next_action": MESSAGES[outcome]}
    if notice and _valid_source(state, args) and args.run_id in state.get("processed_runs", {}):
        result["replacement_run_id"] = state["processed_runs"][args.run_id]
    return result


def prepare_submission(state: dict[str, Any], kind: str, retry: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """Caller holds the session lock and has checked both the slot and retry eligibility."""
    candidate = copy.deepcopy(state)
    scope = _advance(candidate, kind, retry)
    intent = {
        "submission_id": str(uuid.uuid4()), "scope": scope,
        "previous_run_id": state["current_run"]["run_id"] if retry else "",
    }
    payload = _render(candidate, kind, intent["submission_id"])
    state["pending_submission"] = intent
    save_state(state)
    return intent, payload


def _receipt_id(state: dict[str, Any], data: dict[str, Any]) -> str:
    run = data.get("run")
    if not isinstance(run, dict) or not _same_session(state, run, "created_by"):
        return ""
    run_id = run.get("run_id")
    if not _identifier(run_id) or run_id in state.get("processed_runs", {}):
        return ""
    pending = state["pending_submission"]
    if run_id == pending["previous_run_id"]:
        return ""
    if "input" in run:
        if not isinstance(run["input"], dict) or run["input"].get("submission_id") != pending["submission_id"]:
            return ""
    return run_id


def _commit(state: dict[str, Any], run_id: str) -> None:
    intent = state["pending_submission"]
    previous = intent["previous_run_id"]
    scope = intent["scope"]
    if previous and not _matches_current(state, previous):
        die("INTENT_CONFLICT", "先前运行已变化，停止回写。")
    if _advance(state, scope["kind"], bool(previous)) != scope:
        die("INTENT_CONFLICT", "运行阶段已变化，停止回写。")
    if previous:
        state.setdefault("processed_runs", {})[previous] = run_id
    state["current_run"] = {**scope, "run_id": run_id}
    state["current_submission_id"] = intent["submission_id"]
    del state["pending_submission"]
    state.pop("terminal_run", None)
    save_state(state)


def reconcile(state: dict[str, Any], args: argparse.Namespace, query: Query) -> bool:
    """An active run is only a candidate. Prove the exact submission before binding it."""
    pending = state.get("pending_submission")
    if not pending or (is_notice(args) and not _valid_source(state, args)):
        return False
    permission = query("collaborate", "permission", "--session", state["session_id"])
    if not _same_session(state, permission, "caller_bot_id"):
        return False
    candidates = set()
    if _identifier(permission.get("active_run_id")):
        candidates.add(permission["active_run_id"])
    if is_notice(args):
        candidates.add(args.run_id)
    matches = []
    for candidate in candidates:
        if candidate == pending["previous_run_id"]:
            continue
        receipt = query("collaborate", "query", "--run", candidate, "--submission-id", pending["submission_id"])
        if _receipt_id(state, receipt) == candidate:
            matches.append(candidate)
    if len(matches) != 1:
        return False
    _commit(state, matches[0])
    return True


def confirm_submission(args: argparse.Namespace, intent: dict[str, Any], payload: dict[str, Any],
                       data: dict[str, Any] | SubmissionRejected, query: Query) -> dict[str, Any]:
    with locked(args.session):
        state = load_state(args.session)
        if state.get("pending_submission") != intent:
            # Another activation may already have reconciled this receipt.
            return {"submitted": False, "recovery": "ignored", "next_action": MESSAGES["ignored"]}
        if isinstance(data, SubmissionRejected):
            if data.submission_id is None or data.submission_id == intent["submission_id"]:
                del state["pending_submission"]
                save_state(state)
                die("SUBMISSION_REJECTED", "已确认本次未创建运行。请维护者核对权限和运行环境，"
                    "修复后重试原命令。本次停止，不自动重发。", submitted=False)
            data = {}  # A rejection of some other request proves nothing.
        run_id = _receipt_id(state, data)
        if run_id:
            _commit(state, run_id)
        elif not reconcile(state, args, query):
            die("SUBMISSION_PENDING", MESSAGES["pending"], submitted=False, recovery="pending")
        active = state["current_run"]
        result = {
            **active, "phase": state["phase"], "submitted": True, "retry_count": retry_count(state),
        }
        if active["kind"] == "speak":
            return {**result, "announcement": payload["announcement"], "next_action": SUBMITTED_NEXT_ACTION}
        return {**result, "next_action": "立刻结束激活。主持人已提交开投，副屏负责显示开投提示和旧票作废说明；"
                "本次不再播报、不追加工具调用。等待收齐投票后的独立计票节点。"}
