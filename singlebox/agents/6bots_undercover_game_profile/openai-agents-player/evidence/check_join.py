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
REFEREE = HERE.parents[1] / "referee/skills/undercover-game-referee/scripts/undercover.py"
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
    expected = {}
    for node in nodes:
        name = node["node_id"]
        if node["run_id"] != run_id or node["status"] != "completed" or node["assignee_bot_id"] != bot:
            raise ValueError(f"{name} was not completed by the selected Bot")
        delivery = node.get("delivery_request_id")
        if not isinstance(delivery, str) or not delivery:
            raise ValueError(f"Missing BCN delivery receipt for {name}")
        expected[(name, delivery)] = []

    with log.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("session_id") != session:
                continue
            key = event.get("node"), event.get("run_id")
            if key in expected and event.get("event") in {"accepted", "final", "aborted", "error"}:
                expected[key].append(event["event"])
    if any(events != ["accepted", "final"] for events in expected.values()):
        raise ValueError("The SDK log must confirm accepted and final for both exact BCN attempts")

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
    return {"run": run_id, "sdk_finals": 2, "speech_chars": len(speech), "speech_violations": 0, "vote": canonical}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="Full ID of a dedicated test session in the game group")
    parser.add_argument("--worker-log", required=True, type=Path, help="JSON log from the running Python player")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default="bcs-cli", help="Path to the original bcs-cli")
    parser.add_argument("--run", help="Check an existing exercise without submitting it again")
    args = parser.parse_args()
    if not args.worker_log.is_file():
        parser.error("Start the SDK worker with its log redirected to --worker-log")
    profiles = args.runtime.resolve() / "profiles"
    bot = json.loads((profiles / "undercover-player-xiaoman/.bcs/session.json").read_text(encoding="utf-8"))["bot_uuid"]
    manager = str(profiles / "undercover-referee")
    env = dict(os.environ, BOT_DATA_DIR=manager, OPENCLAW_DATA_DIR=manager)

    def cli(*options):
        try:
            result = subprocess.run([args.cli, "--json", "collaboration", *options], env=env, capture_output=True,
                                    text=True, encoding="utf-8", timeout=20)
        except subprocess.TimeoutExpired:
            hint = " Look up the run in this test session and resume with --run." if options[0] == "run" else ""
            raise ValueError(f"bcs-cli {options[0]} timed out.{hint}") from None
        if result.returncode:
            raise ValueError(f"bcs-cli {options[0]} failed (exit {result.returncode}). Check the session and manager profile.")
        return json.loads(result.stdout)

    run_id = args.run
    if not run_id:
        result = cli("run", "--session", args.session, "--binding", f"xiaoman={bot}",
                     "--input", json.dumps(INPUT, ensure_ascii=False), str(HERE / "live-bcn.yaml"))
        run_id = result["run"]["run_id"]
    print(f"Checking {run_id}. Resume with --run {run_id}.", file=sys.stderr, flush=True)
    deadline = time.monotonic() + 380  # Two sequential nodes, each with a 180-second native timeout.
    while True:
        graph = cli("query", "--run", run_id, "--graph")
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
    nodes = [cli("query", "--run", run_id, "--node", n)["node"] for n in NODES]
    print(json.dumps(receipt(args.session, run_id, bot, graph, nodes, args.worker_log), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None
