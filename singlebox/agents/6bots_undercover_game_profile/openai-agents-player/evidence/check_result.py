"""Verify the original referee's local result against the same live BCS session and result file."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
from tempfile import TemporaryDirectory

REFEREE = Path(__file__).resolve().parents[2] / "referee/skills/undercover-game-referee/scripts/undercover.py"


def referee_rules(profile):
    """Compare the running Singlebox referee skill with the copy shipped alongside this example."""
    config = json.loads((profile / "openclaw.json").read_text(encoding="utf-8"))
    workspace = Path(config["agents"]["defaults"]["workspace"]).expanduser()
    if not workspace.is_absolute():
        raise ValueError("The referee workspace must be an absolute path")
    original = REFEREE.parents[1]
    active = workspace / "skills" / original.name
    files = [original / "SKILL.md", REFEREE, *sorted((original / "references").glob("*.md"))]
    checked = []
    for source in files:
        name = source.relative_to(original)
        installed = active / name
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        observed = hashlib.sha256(installed.read_bytes()).hexdigest() if installed.is_file() else None
        checked.append({"path": name.as_posix(), "expected_sha256": expected, "actual_sha256": observed})
    return {"rules_match": all(row["actual_sha256"] == row["expected_sha256"] for row in checked),
            "files": checked}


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


def check_result(session, profile, cli, *, include_summary=False, workflow=None):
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
    args = parser.parse_args()
    profile = args.runtime.resolve() / "profiles/undercover-referee"
    env = dict(os.environ, BOT_DATA_DIR=str(profile), OPENCLAW_DATA_DIR=str(profile))

    def cli(*options):
        result = subprocess.run([args.cli, "--json", *options], env=env, capture_output=True, text=True,
                                encoding="utf-8", timeout=30)
        if result.returncode:
            raise ValueError("bcs-cli could not read this session or its result file; check the server and profile")
        return json.loads(result.stdout)

    try:
        if args.rules:
            if args.show_summary or args.workflow:
                parser.error("--show-summary and --workflow need a session ID")
            rules = referee_rules(profile)
            print(json.dumps(rules, ensure_ascii=False))
            return 0 if rules["rules_match"] else 1
        receipt = check_result(args.session, profile, cli, include_summary=args.show_summary, workflow=args.workflow)
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"Could not verify the game: {error}\n")
    summary = receipt.pop("public_summary", None)
    print(json.dumps(receipt, ensure_ascii=False))
    if summary:
        print("\n" + summary)
    return 0 if receipt["result_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
