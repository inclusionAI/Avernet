"""Verify the original referee's local result against the same live BCS session and result file."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ballot import DECISIONS, opening_clues, public_clues, regular_draw_pool, resolve_ballot, sparse_turn

REFEREE = Path(__file__).resolve().parents[2] / "referee/skills/undercover-game-referee/scripts/undercover.py"


def manager_cli(program, profile, *, timeout=30, env=None):
    """Keep submission and verification on the same referee identity."""
    manager = dict(os.environ if env is None else env, BOT_DATA_DIR=str(profile), OPENCLAW_DATA_DIR=str(profile))

    def call(command, action, *args):
        try:
            result = subprocess.run([program, "--json", command, action, *args], env=manager, timeout=timeout,
                                    capture_output=True, text=True, encoding="utf-8")
        except subprocess.TimeoutExpired:
            hint = " Look up the run and resume with --run." if (command, action) == ("collaboration", "run") else ""
            raise ValueError(f"bcs-cli {action} timed out.{hint}") from None
        if result.returncode:
            raise ValueError(f"bcs-cli {action} failed (exit {result.returncode}). Check the server and profile.")
        return json.loads(result.stdout)

    return call


def adjudicate_text(rules, state, seat, raw):
    """Apply both checks used by votes-set. Overlength alone does not void a ballot."""
    # The split referee keeps this setting in uc_state.
    limit = rules["VOTE_MAX_CHARS"] if "VOTE_MAX_CHARS" in rules else rules["uc_state"].VOTE_MAX_CHARS
    _, violation = rules["check_text"](state, seat, raw, limit)
    target, note = rules["parse_vote"](state, seat, raw)
    if violation and violation != f"超过 {limit} 字":
        target, note = None, "投票内容违规，本票作废"
    return target, note, violation


def referee_rules(profile):
    """Compare the running Singlebox referee skill with the copy shipped alongside this example."""
    config = json.loads((profile / "openclaw.json").read_text(encoding="utf-8"))
    workspace = Path(config["agents"]["defaults"]["workspace"]).expanduser()
    if not workspace.is_absolute():
        raise ValueError("The referee workspace must be an absolute path")
    original = REFEREE.parents[1]
    active = workspace / "skills" / original.name

    def hashes(root):
        return {file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
                for pattern in ("SKILL.md", "scripts/**/*.py", "references/*.md")
                for file in root.glob(pattern) if file.is_file()}

    expected, installed = hashes(original), hashes(active)
    files = [{"path": name, "expected_sha256": expected.get(name), "actual_sha256": installed.get(name)}
             for name in sorted(expected.keys() | installed.keys())]
    return {"rules_match": expected == installed and {"SKILL.md", "scripts/undercover.py"} <= expected.keys(),
            "files": files}


def workflow_progress(session, referee, run_id, cli):
    graph = cli("collaboration", "query", "--run", run_id, "--graph")
    run = graph["run"]
    game = run.get("input") or {}
    if ((run["run_id"], run["session_id"], run["created_by"]) != (run_id, session, referee)
            or not isinstance(game, dict) or game.get("game") != "谁是卧底"):
        raise ValueError("Use a game workflow created by this session's referee")

    outstanding = []
    for node in graph["nodes"]:
        name, status = node["node_id"], node["status"]
        if not re.fullmatch(r"(?:speak|vote)_[1-9][0-9]*|collect|vote_start|tally", name):
            raise ValueError("Expected an original speech or voting workflow")
        if status == "completed":
            continue
        row = {"node": name, "kind": node["kind"], "status": status}
        if status == "failed":
            detail = cli("collaboration", "query", "--run", run_id, "--node", name)["node"]
            if (detail["run_id"], detail["node_id"]) != (run_id, name):
                raise ValueError("BCS returned a failure from another node or workflow")
            # Raw errors and task payloads can include words or private model output.
            error = detail.get("error")
            timeout = re.fullmatch(rf"state-machine node '{name}' timed out after ([0-9]+)ms",
                                   error if isinstance(error, str) else "")
            if timeout and detail["status"] == status and detail["attempt"] == node["attempt"]:
                row["timeout_ms"] = int(timeout[1])
        outstanding.append(row)
    total = len(graph["nodes"])
    return {"run": run_id, "round": game["round"], "status": run["status"],
            "completed_nodes": total - len(outstanding), "total_nodes": total, "outstanding": outstanding}


def assigned_turns(state, seat):
    expected = {}
    retries = 0
    for rnd in state["rounds"]:
        counts = [n for stage in (rnd, rnd.get("pk") or {}) for n in stage.get("renders", {}).values()]
        if any(type(n) is not int or n < 1 for n in counts):
            raise ValueError("Invalid referee attempt count")
        extra = sum(n - 1 for n in counts)
        if extra > 2:
            raise ValueError("Invalid number of retries across regular and PK stages")
        retries += extra
        if seat not in rnd["order"]:
            continue
        for label, stage in (("regular", rnd), ("pk", rnd.get("pk"))):
            if not stage:
                continue
            for kind, field in (("speak", "speeches"), ("vote", "votes")):
                if kind == "speak" and seat not in stage["order"]:
                    continue
                key = (rnd["round"], label, f"{kind}_{seat}")
                if key in expected or str(seat) not in stage[field]:
                    raise ValueError("Missing or repeated referee entry for an assigned player turn")
                expected[key] = (rnd["order"], stage["order"], stage[field][str(seat)],
                                 stage.get("renders", {}).get(kind, 1))
    if retries != len(state.get("processed_runs", {})):
        raise ValueError("The referee did not record one replacement per retry")
    return expected


def player_deliveries(log, session, seat, *, speech_run=None, only_run=None, replaced=()):
    deliveries = {}
    with log.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("session_id") != session:
                continue
            if row.get("node") not in (f"speak_{seat}", f"vote_{seat}"):
                continue
            if only_run is not None and not str(row.get("run_id")).startswith(f"smnode-{only_run}-"):
                continue
            if speech_run is not None:
                prefix = f"smnode-{speech_run}-speak_{seat}-"
                if row["node"] != f"speak_{seat}" or not str(row.get("run_id")).startswith(prefix):
                    continue
            if row.get("event") in DECISIONS | {"accepted", "final", "aborted", "error"}:
                deliveries.setdefault((row["run_id"], row["node"]), []).append(row)
    for (delivery, name), events in deliveries.items():
        match = re.fullmatch(r"smnode-(sm-[a-f0-9-]{36})-" + name + r"-([0-9]+)", delivery)
        names = [event["event"] for event in events]
        closed = names == ["accepted", "final"] or (
            len(names) == 3 and names[0] == "accepted" and names[1] in DECISIONS and names[2] == "final")
        stopped = names in (["accepted"], ["accepted", "aborted"], ["accepted", "error"])
        if not match or not (closed or (match[1] in replaced and stopped)):
            raise ValueError("Expected one accepted and one final event per SDK delivery")
        yield match[1], name, delivery, int(match[2]), events[1] if len(events) == 3 else None


def vote_source(action, game, choices, target, pk):
    """Return only attribution and public reference numbers, never model text or cards."""
    if not action:
        if any(c.seat in choices for c in public_clues(game.get("history")).values()):
            raise ValueError("Missing SDK decision for a ballot with eligible public evidence")
        return {"decision": "unattributed"}
    kind = action["event"]
    if (type(action.get("seat")) is not type(target) or action.get("seat") != target
            or (kind == "fallback_abstain") != (target is None)):
        raise ValueError("The SDK decision disagrees with the counted ballot")
    if kind in ("forced_pk_vote", "fallback_pk_draw") and (not pk or (kind == "forced_pk_vote") != (len(choices) == 1)):
        raise ValueError("The ballot type is inconsistent with the PK candidates")
    if kind == "fallback_regular_draw":
        pool = regular_draw_pool(public_clues(game.get("history")), choices)
        if pk or target not in pool or "refs" in action or "basis" in action:
            raise ValueError("The regular draw does not match the published slate")
    if kind != "vote_evidence":
        return {"decision": kind}
    clues = public_clues(game["history"])
    if not pk:
        clues = opening_clues(clues, choices, game["round"]) or clues
    refs = action.get("refs")
    if (not isinstance(refs, list) or len(refs) not in (1, 2) or any(not isinstance(r, str) or r not in clues for r in refs)
            or clues[refs[0]].seat != target):
        raise ValueError("The cited public speech does not belong to the counted seat")
    if sparse_turn(clues):
        if action.get("basis") != "card" or (len(refs) == 2 and clues[refs[1]].seat == target):
            raise ValueError("Invalid source for a ranked ballot")
    else:
        draft = json.dumps({"lead": refs[0], "context": refs[1] if len(refs) == 2 else None})
        if resolve_ballot(draft, choices, clues) != (target, action["basis"], refs):
            raise ValueError("The recorded evidence does not support this type of ballot")
    return {"decision": kind, "basis": action["basis"], "refs": refs}


def player_identity(profile):
    identity = profile.parent / "undercover-player-xiaoman/.bcs/session.json"
    return json.loads(identity.read_text(encoding="utf-8"))["bot_uuid"]


def player_seat(state, bot):
    seats = [s["seat"] for s in state["seats"] if s.get("kind") == "bot" and s.get("bot_uuid") == bot]
    if not bot or len(seats) != 1:
        raise ValueError("The local Xiaoman identity must occupy exactly one seat")
    return seats[0]


def verified_game(state, cli, run_id, status, *, unlogged=None):
    graph = cli("collaboration", "query", "--run", run_id, "--graph")
    run = graph["run"]
    game = run["input"]
    if (not isinstance(game, dict) or type(game.get("round")) is not int
            or (run["run_id"], run["session_id"], run["created_by"], run["status"], game.get("game")) !=
            (run_id, state["session_id"], state["referee_uuid"], status, "谁是卧底")):
        raise ValueError("BCS game, referee or run status does not match the SDK log")
    if unlogged is not None:
        nodes = graph.get("nodes")
        if not isinstance(nodes, list) or any(
                n["node_id"] == unlogged and (n.get("delivery_request_id") or n["status"] not in ("pending", "skipped"))
                for n in nodes):
            raise ValueError("Missing SDK log for a possibly dispatched predecessor")
    return game


def verified_delivery(state, bot, cli, run_id, name, delivery, attempt, *, replaced=False):
    game = verified_game(state, cli, run_id, "failed" if replaced else "completed")
    node = cli("collaboration", "query", "--run", run_id, "--node", name)["node"]
    if (type(node.get("attempt")) is not int or (not replaced and node["status"] != "completed")
            or (node["run_id"], node["node_id"], node["assignee_bot_id"],
                node["delivery_request_id"], node["attempt"]) !=
            (run_id, name, bot, delivery, attempt)):
        raise ValueError("BCS session, referee, player or exact delivery does not match the SDK log")
    if replaced:
        return game, None  # A different seat can fail after this node has already finished.
    if not isinstance(node.get("artifact_text"), str) or not node["artifact_text"].strip():
        raise ValueError("No text artifact for this completed player delivery")
    return game, node["artifact_text"].strip()


def speech_handoff(state, bot, log, cli, run):
    """Report lengths and rule outcomes for a completed speech run, never any text or ballot."""
    seat = player_seat(state, bot)
    entries = list(player_deliveries(log, state["session_id"], seat, speech_run=run))
    if not entries:
        return None
    if len(entries) != 1:
        raise ValueError("Expected one speech delivery for this workflow")
    run_id, name, delivery, attempt, _ = entries[0]
    game, raw = verified_delivery(state, bot, cli, run_id, name, delivery, attempt)
    rounds = [r for r in state["rounds"] if r["round"] == game["round"]]
    if len(rounds) != 1:
        raise ValueError("No unique referee round for this workflow")
    stage = rounds[0].get("pk") if "本次是 PK" in game["rule"] else rounds[0]
    saved = (stage or {}).get("speeches", {}).get(str(seat))
    if not saved:
        return None
    judge = runpy.run_path(str(REFEREE))
    _, violation = judge["check_text"](state, seat, raw, judge["SPEECH_MAX_CHARS"])
    return {"node": name, "sdk_chars": len(raw), "referee_chars": len(saved["raw"]),
            "same_raw": raw == saved["raw"], "source_violation": bool(violation),
            "recorded_violation": bool(saved["violation"])}


def check_retries(state, cli, previous, discarded, turn, game, renders):
    """Walk back from the counted run. Only the opening and submission ID change on retry."""
    run = turn["run"]
    # Legacy v6 did not bind submissions. It can only prove a single attempt.
    if renders == 1 and run not in previous and state.get("version", 6) == 6 and "submission_id" not in game:
        return
    seen = {game.get("submission_id")}
    for _ in range(renders - 1):
        run = previous.get(run)
        if not isinstance(run, str) or not re.fullmatch(r"sm-[a-f0-9-]{36}", run):
            raise ValueError("Missing predecessor for this retry")
        if run in discarded:
            name, old = discarded.pop(run)
            if name != turn["node"]:
                raise ValueError("Replaced SDK node belongs to another turn")
        else:
            # A stage can fail before this seat receives its task.
            old = verified_game(state, cli, run, "failed", unlogged=turn["node"])
        if any(old.get(k) != game.get(k) for k in ("round", "phase", "rule", "alive", "history", "voteHistory")):
            raise ValueError("Retry does not match the original round, stage or public evidence")
        seen.add(old.get("submission_id"))
    if run in previous or len(seen) != renders or not all(isinstance(s, str) and s.strip() for s in seen):
        raise ValueError("Ambiguous retry chain or submission ID")
    if renders > 1:
        turn["retries"] = renders - 1


def player_receipt(state, bot, log, cli, judge, *, counted_votes=False):
    """Reconcile every assigned speech and vote, including PK, after the public reveal."""
    seat = player_seat(state, bot)
    replaced = state.get("processed_runs", {})
    if not isinstance(replaced, dict):
        raise ValueError("Invalid referee replacement history")
    expected = assigned_turns(state, seat)
    turns = []
    previous = {new: old for old, new in replaced.items()}
    if len(previous) != len(replaced):
        raise ValueError("A retry cannot replace multiple runs")
    discarded, completed = {}, []
    for run_id, name, delivery, attempt, action in player_deliveries(log, state["session_id"], seat, replaced=replaced):
        game, raw = verified_delivery(state, bot, cli, run_id, name, delivery, attempt, replaced=run_id in replaced)
        if run_id in replaced:
            if run_id in discarded:
                raise ValueError("Repeated delivery in a failed run")
            discarded[run_id] = name, game
            continue
        completed.append((run_id, name, action, game, raw))
    for run_id, name, action, game, raw in completed:
        voting = name.startswith("vote_")
        if (voting and game.get("phase") not in ("投票", "PK 投票")) or (not voting and "phase" in game):
            raise ValueError("BCS phase does not match the assigned node")
        pk = game.get("phase") == "PK 投票" if voting else "本次是 PK" in game["rule"]
        label = "pk" if pk else "regular"
        entry = expected.pop((game["round"], label, name), None)
        if not entry:
            raise ValueError("Unexpected or repeated SDK turn")
        living, speakers, saved, renders = entry
        if raw != saved["raw"] and not (voting and counted_votes):
            raise ValueError("BCS player artifact differs from the referee record")
        turn = {"run": run_id, "round": game["round"], "stage": label, "node": name}
        check_retries(state, cli, previous, discarded, turn, game, renders)
        if voting:
            at_vote = {**state, "seats": [{**s, "alive": s["seat"] in living} for s in state["seats"]],
                       "rounds": [{"pk": {"order": speakers}} if pk else {}]}
            target, reason, _ = adjudicate_text(judge, at_vote, seat, raw)
            recorded = saved["raw"]
            if (not isinstance(recorded, str) or not recorded.strip() or recorded != recorded.strip()
                    or adjudicate_text(judge, at_vote, seat, recorded) != (target, reason, saved.get("violation"))):
                raise ValueError("The archive disagrees with the referee's ballot and violation checks")
            canonical = "我弃权" if reason == "弃权" else f"我投{target}号"
            if ((target is None and reason != "弃权") or saved["target"] != target
                    or saved["note"] != reason or raw != canonical or saved["display"] != raw):
                raise ValueError("The original referee did not count this canonical ballot")
            if counted_votes:
                turn["same_verbatim"] = recorded == raw
            turn["ballot"] = raw
            choices = tuple(n for n in speakers if n != seat)
            turn.update(vote_source(action, game, choices, target, pk))
        else:
            if action:
                raise ValueError("Unexpected ballot decision in a speech delivery")
            _, violation = judge["check_text"](state, seat, raw, judge["SPEECH_MAX_CHARS"])
            turn.update(chars=len(raw), violation=bool(violation or saved["violation"]))
        turns.append(turn)
    if discarded:
        raise ValueError("No verified successor for a replaced SDK delivery")
    if not turns or expected:
        raise ValueError("The SDK log does not cover all assigned speech and vote nodes")
    votes = [t["ballot"] for t in turns if "ballot" in t]
    return {"seat": seat, "speeches": len(turns) - len(votes),
            "speech_violations": sum(t.get("violation", False) for t in turns),
            "valid_votes": len(votes) - votes.count("我弃权"), "abstentions": votes.count("我弃权"), "turns": turns}


def check_result(session, profile, cli, *, include_summary=False, workflow=None, player_log=None, counted_votes=False):
    group, _, suffix = session.partition(":")
    if not group or not suffix:
        raise ValueError("Use the full BCS game session ID")
    referee = json.loads((profile / ".bcs/session.json").read_text(encoding="utf-8"))["bot_uuid"]
    details = cli("session", "get", session)
    managers = [p["bot_uuid"] for p in details["participants"]
                if str(p.get("actor_kind")).lower() == "bot" and p.get("role") in ("manager", "driver")]
    if (details.get("session_id") != session or details.get("id", session) != session
            or not referee or managers != [referee]):
        raise ValueError("The requested session and local referee must match the BCS manager")
    receipt = {"session_suffix": suffix, "bcs_status": details["status"],
               "referee_phase": None, "round": None, "result_verified": False}
    if workflow:
        receipt["workflow"] = workflow_progress(session, referee, workflow, cli)
    filename = re.sub(r"[^A-Za-z0-9_.-]", "_", session) + ".json"
    path = profile / "undercover-game" / filename
    if not path.is_file():
        return {**receipt, "status": "referee_state_not_found"}
    state = json.loads(path.read_text(encoding="utf-8"))
    if (state["session_id"], state["referee_uuid"]) != (session, referee):
        raise ValueError("The saved game belongs to a different session or referee")
    receipt.update(referee_phase=state["phase"], round=state["round"])
    if state["phase"] != "FINISHED" or details["status"] != "completed":
        if workflow and player_log is not None and receipt["workflow"]["status"] == "completed":
            speech = speech_handoff(state, player_identity(profile), player_log, cli, workflow)
            if speech is not None:
                receipt["workflow"]["speech"] = speech
        return {**receipt, "status": "waiting_for_both_terminals"}
    if not state.get("revealed_at") or not state.get("result_file_id"):
        return {**receipt, "status": "missing_reveal_or_result_file"}

    judge = runpy.run_path(str(REFEREE))
    expected = judge["build_public_result"](state)
    name = judge["current_stage"](state)["result_file"]
    if (expected != state.get("public_result") or expected["winner"] not in ("civilian", "undercover")
            or not name or state["result"]["round"] != state["round"]):
        return {**receipt, "status": "inconsistent_referee_result"}

    file_id = state["result_file_id"]
    offset = 0
    while True:
        page = cli("session", "file", "list", "--session", session, "--prefix", name,
                   "--limit", "100", "--offset", str(offset))
        files = page["items"]
        if any(f.get("file_id") == file_id and f.get("session_id") == session and f.get("file_name") == name
               and str(f.get("status")).lower() == "ready" and str(f.get("owner", {}).get("actor_kind")).lower() == "bot"
               and f["owner"].get("actor_id") == referee for f in files):
            break
        offset += len(files)
        if not files or offset >= page["total"]:
            return {**receipt, "status": "referee_file_not_found"}
    with TemporaryDirectory() as temp:
        target = Path(temp) / "result.json"
        cli("session", "file", "download", "--session", session, "--file-id", file_id, "--out", str(target))
        raw = target.read_bytes()
        published = json.loads(raw)
    if published != expected:
        return {**receipt, "status": "published_result_differs"}
    receipt.update(status="verified", result_verified=True, winner=expected["winner"],
                   result_sha256=hashlib.sha256(raw).hexdigest())
    if player_log is not None:
        bot = player_identity(profile)
        receipt["player"] = player_receipt(state, bot, player_log, cli, judge, counted_votes=counted_votes)
        if counted_votes:
            receipt["player"]["vote_check"] = "same_referee_decision"
    if include_summary:
        receipt["public_summary"] = published["summary"]
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--session", help="Full game session ID")
    source.add_argument("--rules", action="store_true", help="Compare the installed referee skill with this checkout")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default="bcs-cli", help="Path to the original bcs-cli")
    parser.add_argument("--show-summary", action="store_true", help="Print the verified public reveal and ballot history")
    parser.add_argument("--workflow", metavar="RUN", help="Show live node status for a speech or vote workflow on this table")
    parser.add_argument("--player-log", type=Path, help="Check a completed speech workflow or all turns after settlement")
    parser.add_argument("--counted-votes", action="store_true",
                        help="Reparse both ballot texts with the stock judge and report exact matches separately")
    args = parser.parse_args()
    if args.counted_votes and not args.player_log:
        parser.error("--counted-votes requires --player-log")
    profile = args.runtime.resolve() / "profiles/undercover-referee"
    cli = manager_cli(args.cli, profile)
    try:
        if args.rules:
            if args.show_summary or args.workflow or args.player_log:
                parser.error("--show-summary, --workflow and --player-log need a session ID")
            rules = referee_rules(profile)
            print(json.dumps(rules, ensure_ascii=False))
            return 0 if rules["rules_match"] else 1
        receipt = check_result(args.session, profile, cli, include_summary=args.show_summary, workflow=args.workflow,
                               player_log=args.player_log, counted_votes=args.counted_votes)
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"Could not verify the game: {error}\n")
    summary = receipt.pop("public_summary", None)
    print(json.dumps(receipt, ensure_ascii=False))
    if summary:
        print("\n" + summary)
    return 0 if receipt["result_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
