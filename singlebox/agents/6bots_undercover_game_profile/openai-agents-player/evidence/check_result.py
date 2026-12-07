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


def check_result(session, profile, cli, *, include_summary=False):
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
    parser.add_argument("--session", required=True, help="Full game session ID")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default="bcs-cli", help="Path to the original bcs-cli")
    parser.add_argument("--show-summary", action="store_true", help="Print the verified public reveal and ballot history")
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
        receipt = check_result(args.session, profile, cli, include_summary=args.show_summary)
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"Could not verify the game: {error}\n")
    summary = receipt.pop("public_summary", None)
    print(json.dumps(receipt, ensure_ascii=False))
    if summary:
        print("\n" + summary)
    return 0 if receipt["result_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
