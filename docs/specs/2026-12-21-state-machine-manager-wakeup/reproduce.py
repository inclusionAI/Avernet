"""Reproduce #2610 against an isolated local BCS, with a positive control."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[3]
BCS = ROOT / "apps/bcs"
STORIES = BCS / "scripts/e2e-test"
SKILL = ROOT / "singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee"
sys.path[:0] = [str(STORIES), str(SKILL / "scripts")]
import undercover
from result_queue_story import ResultQueueStory


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start(stack, tmp, binary):
    # Run a private server. Never alter an existing BCS instance's queue policy.
    config = (BCS / "configs/bcs-config-local.toml").read_text()
    assert 'bind = "127.0.0.1"' in config and 'path = "bcs.db"' in config
    config = config.replace("port = 21000", "port = 0").replace('mock_user_id = "000000"', 'mock_user_id = "001"')
    config = config.replace("allow_loopback = false", "allow_loopback = true")
    config = config.replace("[bcsfuse]\nenabled = true", "[bcsfuse]\nenabled = false")
    conf = tmp / "bcs-config-local.toml"
    conf.write_text(config)
    env = dict(SERVER_ENV="local", RUST_LOG="info", NO_COLOR="1", BCS_DATA_DIR=str(tmp), BCS_AUTH_MOCK="1",
               AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=secrets.token_hex(32),
               BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=secrets.token_hex(32))
    log = stack.enter_context((tmp / "server.log").open("w"))
    server = subprocess.Popen([binary, "-c", conf], cwd=tmp, env=env, stdout=log, stderr=log)
    stack.callback(stop, server)
    ready = tmp / "ready"
    mock = subprocess.Popen([sys.executable, STORIES / "http_provider_judge_mock.py", "--ready-file", ready],
                            cwd=tmp, stdout=subprocess.DEVNULL)
    stack.callback(stop, mock)
    for _ in range(200):
        if server.poll() is not None or mock.poll() is not None:
            raise RuntimeError("BCS or the local provider exited during startup")
        # Only use the endpoint that our child reports after binding its own port.
        lines = (tmp / "server.log").read_text(errors="replace").splitlines()
        record = next((line.partition("BCS_LISTENING ")[2] for line in lines if "BCS_LISTENING " in line), None)
        if record and ready.exists() and ready.read_text().strip():
            address = json.loads(record)["address"]
            assert address.startswith("127.0.0.1:")
            args = SimpleNamespace(base_url=f"http://{address}", mock_url=ready.read_text().strip(),
                                   mock_sink_url=None, human="001")
            story = ResultQueueStory(args)
            try:
                story.request("/health")
                return story
            except URLError:
                pass
        time.sleep(0.1)
    raise TimeoutError("Local servers did not start")


def register_players(story):
    # The existing story provides the referee (driver) and the first player.
    for number in range(3, 7):
        provider = story.provider
        bot = story.post(f"/providers/{provider['provider_id']}/bots", {
            "name": f"Seat {number}", "summary": "Undercover test player", "owners": ["001"],
            "provider_bot_ref": uuid.uuid4().hex, "domains": ["release"], "skills": ["review"],
            "scopes": ["local"],
        }, headers={"Authorization": "Bearer " + provider["provider_admin_token"]})
        story.bots.append(bot)
        story.request(f"/bots/{bot['bot_uuid']}/visibility", {"visibility": "public"}, method="PUT")
        story.post("/friends/request", {"from_bot": story.args.driver, "to_bot": bot["bot_uuid"]})
    story.replace_policy(story.test_policy)


def begin(story, db, timeout_ms, bot_only):
    story.post("/control/provider/clear", mock=True)
    group = story.post("/groups", {
        "driver_bot": story.args.driver, "group_strategy": "manager_worker", "label": "Undercover",
        "participants": [{"bot_uuid": story.args.driver, "role": "manager"}]
                        + [{"bot_uuid": b["bot_uuid"], "role": "worker"} for b in story.bots[1:]]
                        + [{"bot_uuid": "human_001", "role": "worker"}],
    })
    gid = group["id"]
    story.groups.append(gid)
    sid = story.post(f"/groups/{gid}/sessions", {"session_title": "Undercover"})["session_id"]

    # Group creation opens a default session. A second SessionStart precedes the game.
    def sent():
        return [r for r in story.captured() if r["body"].get("method") == "chat.send"
                and r["body"]["to_bot"]["provider_bot_ref"] == story.driver["provider_bot_ref"]]

    for index in range(2):
        req = story.wait("session opening", sent, lambda rows: len(rows) > index)[index]
        story.callback(req, story.driver, "ready")
    story.wait("opening deliveries", lambda: db.execute(
        "SELECT count(*) FROM bcs_message_deliveries WHERE group_id=? AND target_bot_id=? "
        "AND kind='send' AND status='completed'", (gid, story.args.driver)).fetchone()[0], lambda n: n == 2)
    [(opening,)] = db.execute("SELECT delivery_id FROM bcs_message_deliveries WHERE session_id=? "
                              "AND target_bot_id=?", (sid, story.args.driver)).fetchall()
    state = json.loads((SKILL / "tests/fixtures/flow_baseline.json").read_text())[0]["state"]
    state.update(session_id=sid, group_id=gid, human_actor_id="human_001", referee_uuid=story.args.driver,
                 round=0, rounds=[], phase="AWAIT_START")
    bots = iter(story.bots[1:])
    for seat in state["seats"]:
        if seat["kind"] == "bot":
            seat["bot_uuid"] = next(bots)["bot_uuid"]
        elif bot_only:
            # A human cannot cancel a Bot-created run containing HumanInput.
            seat["alive"] = False
    undercover.save_state(state)
    data = undercover.prepare_speak_run(sid, retry=False)
    yaml = Path(data["yaml_path"]).read_text()
    default = f"node_timeout_ms: {undercover.HUMAN_NODE_TIMEOUT_MS}"
    assert yaml.count(default) == int(not bot_only)
    bindings = dict(entry.split("=", 1) for entry in data["bindings"])
    story.post("/control/provider/clear", mock=True)
    view = story.post(f"/sessions/{sid}/state-machine-runs", {
        "definition_yaml": yaml.replace(default, f"node_timeout_ms: {timeout_ms}"),
        "input": json.loads(Path(data["input_path"]).read_text()),
        "participant_bindings": {k: {"source": "manual", "bot_ids": [v]} for k, v in bindings.items()},
    }, headers={"Authorization": "Bearer " + story.driver["bot_runtime_token"]})
    return sid, view["run"]["run_id"], opening


def observe(story, db, case, timeout_ms, seconds):
    sid, run_id, opening = begin(story, db, timeout_ms, bot_only=case == "aborted")
    path = f"/state-machine-runs/{run_id}"

    def sends():
        return [r for r in story.captured() if r["body"].get("method") == "chat.send"
                and r["body"].get("session_id") == sid]

    def reply(index, bot):
        req = story.wait("player or referee dispatch", sends, lambda rows: len(rows) > index)[index]
        assert req["body"]["to_bot"]["provider_bot_ref"] == bot["provider_bot_ref"], (index, req["body"]["id"])
        story.callback(req, bot, f"fixture-{index}")

    if case == "aborted":
        first = story.wait("first player", sends, bool)[0]
        assert first["body"]["to_bot"]["provider_bot_ref"] == story.observer["provider_bot_ref"]
    else:
        reply(0, story.observer)
        pending = story.wait("human seat", lambda: story.request(path + "/pending-human-nodes"), bool)
        assert pending[0]["node_id"] == "speak_2"
    started = time.monotonic()
    if case == "completed":
        story.post(path + "/nodes/speak_2/respond", {"content": "fixture-human"})
        for index, bot in enumerate(story.bots[2:] + [story.driver], start=1):
            reply(index, bot)
    elif case == "aborted":
        story.post(path + "/cancel", {"reason": "fixture cancellation"},
                   headers={"Authorization": "Bearer " + story.driver["bot_runtime_token"]})

    deadline = started + timeout_ms / 1000 + 20
    while True:
        view = story.request(path)
        if view["run"]["status"] in ("completed", "aborted", "failed"):
            break
        if time.monotonic() > deadline:
            raise TimeoutError("No terminal run")
        time.sleep(0.2)
    elapsed = time.monotonic() - started
    assert view["run"]["status"] == case
    if case == "completed":
        reply(6, story.driver)  # Result Send, distinct from the collect node.
        story.wait("completed result", lambda: db.execute(
            "SELECT status FROM bcs_message_deliveries WHERE session_id=? AND target_bot_id=? "
            "AND source_message_id=?", (sid, story.args.driver, "state-machine-result:" + run_id)
        ).fetchone(), lambda row: row == ("completed",))
    else:
        time.sleep(seconds)
    events = db.execute("SELECT event_type FROM bcs_events WHERE run_id=? AND event_type LIKE 'state_machine.run.%' ORDER BY sequence",
                        (run_id,)).fetchall()
    rows = db.execute("SELECT kind, status FROM bcs_message_deliveries WHERE session_id=? "
                      "AND target_bot_id=? AND delivery_id<>?", (sid, story.args.driver, opening)).fetchall()
    timeout = db.execute("SELECT count(*) FROM bcs_collaboration_events WHERE state_machine_run_id=? "
                         "AND node_id='speak_2' AND event_type='state_machine.node.timeout'", (run_id,)).fetchone()[0]
    runs = db.execute("SELECT count(*) FROM bcs_state_machine_runs WHERE session_id=?", (sid,)).fetchone()[0]
    session = db.execute("SELECT session_kind, status FROM bcs_group_sessions WHERE session_id=?", (sid,)).fetchone()
    assert session == ("chat", "running")
    captured = sends()
    count = len(captured)
    manager = sum(req["body"]["to_bot"]["provider_bot_ref"] == story.driver["provider_bot_ref"]
                  for req in captured)
    if case == "failed":
        story.post(path + "/nodes/speak_2/respond", {"content": "late"}, status=409)
        assert story.request(path)["run"]["status"] == "failed"
    print(json.dumps(dict(status=case, elapsed_s=round(elapsed, 3), observe_s=seconds if case != "completed" else 0,
                          session=session, timeout_events=timeout, run_events=[e[0] for e in events],
                          manager_deliveries=rows, provider_sends=count, manager_sends=manager, runs=runs)), flush=True)
    assert timeout == int(case == "failed") and runs == 1
    assert ("state_machine.run.started",) in events
    if case == "completed":
        assert events.count(("state_machine.run.completed",)) == 1 and rows == [("send", "completed")]
        assert count == 7 and manager == 2
    else:
        assert not rows and count == 1 and manager == 0 and (f"state_machine.run.{case}",) not in events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=BCS / "target/debug/bcs")
    parser.add_argument("--human-ms", type=int, default=5000)
    parser.add_argument("--observe", type=int, default=60)
    args = parser.parse_args()
    if not __debug__ or min(args.human_ms, args.observe) <= 0:
        parser.error("Enable assertions and use positive durations")
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        tmp = Path(work)
        os.environ["BOT_DATA_DIR"] = work
        story = start(stack, tmp, args.binary.resolve())
        story.setup()
        register_players(story)
        db = stack.enter_context(closing(sqlite3.connect((tmp / "bcs.db").as_uri() + "?mode=ro", uri=True)))
        for case in ("completed", "failed", "aborted"):
            observe(story, db, case, args.human_ms, args.observe)


if __name__ == "__main__":
    main()
