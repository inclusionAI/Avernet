"""Submit or recheck the two-node onboarding exercise on a local BCN table."""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from evidence.check_result import REFEREE, player_deliveries, vote_source

INPUT = {"round": 1, "history": [{"round": 1, "speeches": [
    {"seat": 1, "text": "我出门会放在包里，停电时很方便。"},
    {"seat": 2, "text": "我摆在桌上，用完还得清理滴下的东西。"},
]}]}
NODES = ("speak_4", "vote_4")


def receipt(session, run_id, bot, graph, nodes, log):
    run = graph["run"]
    if (run["run_id"], run["session_id"], run["status"], run["input"]) != (run_id, session, "completed", INPUT):
        raise ValueError("BCS did not complete the onboarding exercise in the requested session")
    if graph["definition"]["name"] != "Python 小满 BCN 产物联调":
        raise ValueError("This is not the stock onboarding exercise")
    if [n["node_id"] for n in nodes] != list(NODES):
        raise ValueError("Expected the exercise speech and vote nodes")
    expected = set()
    for node in nodes:
        name = node["node_id"]
        if node["run_id"] != run_id or node["status"] != "completed" or node["assignee_bot_id"] != bot:
            raise ValueError(f"{name} was not completed by the selected Bot")
        delivery = node.get("delivery_request_id")
        if not isinstance(delivery, str) or not delivery:
            raise ValueError(f"Missing BCN delivery receipt for {name}")
        if type(node.get("attempt")) is not int:
            raise ValueError(f"Missing BCS delivery attempt for {name}")
        expected.add((name, delivery, node["attempt"]))

    # Use the same ordering, run and source checks as a completed game.
    actions = {(name, key, attempt): action for _, name, key, attempt, action
               in player_deliveries(log, session, 4, only_run=run_id)}
    if set(actions) != expected:
        raise ValueError("The SDK log does not match both BCS delivery attempts")
    speech_action, decision = (actions[n["node_id"], n["delivery_request_id"], n["attempt"]] for n in nodes)
    if speech_action or not decision:
        raise ValueError("Expected exactly one SDK decision on the vote node")

    facts = runpy.run_path(str(REFEREE))
    state = {"words": {"civilian": "手电筒", "undercover": "蜡烛"}, "rounds": [], "seats": [
        {"seat": seat, "kind": "bot", "display": f"测试席{seat}", "bot_uuid": f"fixture-{seat}", "alive": True,
         "word": "手电筒" if seat == 4 else "蜡烛"} for seat in (1, 2, 4)]}
    speech, vote = (n["artifact_text"] for n in nodes)
    if not isinstance(speech, str) or not speech.strip() or facts["check_text"](state, 4, speech, 25)[1]:
        raise ValueError("The stock referee rejected the speech")
    if not isinstance(vote, str):
        raise ValueError("BCS did not return a text ballot")
    target, reason = facts["parse_vote"](state, 4, vote)
    if target in (1, 2):
        canonical = f"我投{target}号"
    elif reason == "弃权":
        canonical = "我弃权"
    else:
        raise ValueError("The stock referee rejected the ballot")
    if vote != canonical:
        raise ValueError("Expected a single canonical SDK ballot")
    source = vote_source(decision, INPUT, (1, 2), target, False)
    if source["decision"] == "fallback_regular_draw":
        raise ValueError("The exercise ended in a draw without a model citation. Check the model and retry.")
    return {"run": run_id, "sdk_finals": 2, "speech_chars": len(speech), "speech_violations": 0, "vote": canonical}


def onboarding_timing(session, details, run):
    """Measure from creation of the dedicated session to the verified run's completion on BCS."""
    session_id = details.get("session_id", details.get("id"))
    if session_id != session or details.get("id", session) != session or run.get("session_id") != session:
        raise ValueError("The onboarding clock and exercise must belong to the same BCS session")
    started, submitted, finished = details.get("created_at"), run.get("created_at"), run.get("completed_at")
    if (any(type(stamp) is not int for stamp in (started, submitted, finished))
            or not 0 < started <= submitted <= finished or run.get("status") != "completed"):
        raise ValueError("BCS did not supply ordered session creation and completed run timestamps")
    elapsed_ms = finished - started
    return {"session_created_at_ms": started, "run_created_at_ms": submitted, "run_completed_at_ms": finished,
            "elapsed_seconds": elapsed_ms / 1000, "within_30_minutes": elapsed_ms <= 30 * 60 * 1000}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="Full ID of a dedicated test session in the game group")
    parser.add_argument("--worker-log", type=Path, help="SDK log (default: undercover-openai-agents/xiaoman.log under --runtime)")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default="bcs-cli", help="Path to the original bcs-cli")
    parser.add_argument("--run", help="Check an existing exercise without submitting it again")
    parser.add_argument("--time-from-session", action="store_true",
                        help="Measure from BCS test session creation to completion of both exercise nodes")
    args = parser.parse_args()
    worker_log = args.worker_log or args.runtime / "undercover-openai-agents/xiaoman.log"
    if not worker_log.is_file():
        parser.error(f"No SDK log at {worker_log}. Check --runtime or supply --worker-log.")
    profiles = args.runtime.resolve() / "profiles"
    bot = json.loads((profiles / "undercover-player-xiaoman/.bcs/session.json").read_text(encoding="utf-8"))["bot_uuid"]
    manager = str(profiles / "undercover-referee")
    env = dict(os.environ, BOT_DATA_DIR=manager, OPENCLAW_DATA_DIR=manager)

    def cli(group, *options):
        try:
            result = subprocess.run([args.cli, "--json", group, *options], env=env, capture_output=True,
                                    text=True, encoding="utf-8", timeout=20)
        except subprocess.TimeoutExpired:
            hint = " Look up the run in this test session and resume with --run." if group == "collaboration" and options[0] == "run" else ""
            raise ValueError(f"bcs-cli {options[0]} timed out.{hint}") from None
        if result.returncode:
            raise ValueError(f"bcs-cli {options[0]} failed (exit {result.returncode}). Check the session and manager profile.")
        return json.loads(result.stdout)

    run_id = args.run
    if run_id is not None and not run_id.strip():
        parser.error("Use the original run ID to recheck the exercise.")
    if run_id is None:
        result = cli("collaboration", "run", "--session", args.session, "--binding", f"xiaoman={bot}",
                     "--input", json.dumps(INPUT, ensure_ascii=False), str(HERE / "live-bcn.yaml"))
        run_id = result["run"]["run_id"]
    print(f"Checking {run_id}. Resume with --run {run_id}.", file=sys.stderr, flush=True)
    deadline = time.monotonic() + 380  # Two sequential nodes, each with a 180-second native timeout.
    while True:
        graph = cli("collaboration", "query", "--run", run_id, "--graph")
        run = graph["run"]
        if run["session_id"] != args.session or run["run_id"] != run_id or run.get("input") != INPUT:
            raise ValueError("Run does not match this session and exercise input")
        if run["status"] == "completed":
            break
        if run["status"] not in {"pending", "running"} or time.monotonic() >= deadline:
            raise ValueError(f"BCS run {run_id} has status {run['status']}. Inspect it with bcs-cli collaboration query.")
        time.sleep(1)
    if sorted(n["node_id"] for n in graph["nodes"]) != list(NODES):
        raise ValueError("BCS graph does not contain exactly the exercise nodes")
    nodes = [cli("collaboration", "query", "--run", run_id, "--node", n)["node"] for n in NODES]
    result = receipt(args.session, run_id, bot, graph, nodes, worker_log)
    if args.time_from_session:
        details = cli("session", "get", args.session)
        result["timing"] = onboarding_timing(args.session, details, graph["run"])
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None
