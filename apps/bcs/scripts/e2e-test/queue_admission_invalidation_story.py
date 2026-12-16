#!/usr/bin/env python3
"""A deterministic admission rejection releases only truly unused runs.

The bounded admission cycle added the caller-observable phase contract (review
R5): an admission error that PROVES no commit (`Conflict`/`Conflict/Invalid/`
`Contention`) releases the operation's pre-registered runs, while ambiguous
outcomes retain them. No shared-stack story ever drives an admission error —
every queued send in the suite succeeds — so that release branch and the
bounded-retry classification stay dark under the SQLite E2E stack.

This story forces the one admission failure that black-box SQLite can produce
deterministically: the canonical Session sequence is advanced to i64::MAX via
SQL (no public API can; the row injection follows delivery_fault_isolation),
so the next chat.send admission fails `checked_add` with
`Invalid("session_sequence_exhausted")`. The story then asserts the failure is
surfaced without duplicating transport work:

1. a queued mention send settles its deliveries deterministically;
2. after the sequence is exhausted, the same send shape is refused;
3. no message or delivery rows appear for the refused send (nothing committed);
4. the server log carries the queue-admission warn with the underlying
   classification, proving the rejected-release branch executed.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))

from caller_identity_story import WorkbenchSocket, segment  # noqa: E402
from local_principal_env import isolated_principal_env  # noqa: E402

I64_MAX = 9223372036854775807


class AdmissionInvalidationStory:
    def __init__(self, base_url: str, db_path, log_path) -> None:
        self.base_url = base_url
        self.db_path = db_path
        self.log_path = log_path
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # staff_no only accepts ASCII letters and digits — no hyphens.
        self.human = "queueadmission" + uuid.uuid4().hex[:8]
        self.checks = 0
        self.bots: list[dict] = []
        self.provider = {}
        self.group_id = ""
        self.session_id = ""
        self.ws: WorkbenchSocket | None = None

    def request(self, method: str, path: str, body=None, *, status: int | None = None,
                headers: dict | None = None):
        base = {"Content-Type": "application/json", "X-Mock-User-Id": self.human,
                "X-Mock-Nick-Name": "Queue admission operator"}
        base.update(headers or {})
        request = urllib.request.Request(self.base_url + path, method=method, headers=base,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            response = self.http.open(request, timeout=30)
        except urllib.error.HTTPError as failure:
            response = failure
        with response:
            code, raw = response.code, response.read()
        expected = f"HTTP {code}, expected {status}" if status is not None else f"HTTP {code}"
        assert code == status if status is not None else 200 <= code < 300, (
            f"{method} {path.split('?', 1)[0]}: {expected};"
            f" body={raw.decode(errors='replace')[:500]}")
        self.checks += 1
        return json.loads(raw) if raw else {}

    def setup_flows(self) -> None:
        self.request("POST", "/me/ensure-human", {})
        self.provider = self.request("POST", "/providers", {
            "name": "Queue admission provider",
            "webhook_url": "http://127.0.0.1:1/never-called",
            "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
            "coordination": {"mode": "native_tool"},
        })
        for name in ("driver", "observer"):
            bot = self.request("POST", f"/providers/{segment(self.provider['provider_id'])}/bots", {
                "name": "Queue admission " + name,
                "summary": "Deterministic admission rejection target",
                "owners": [self.human],
                "provider_bot_ref": uuid.uuid4().hex,
                "domains": ["release"], "skills": ["review"], "scopes": ["local"],
            }, headers={"Authorization": "Bearer " + self.provider["provider_admin_token"]})
            self.bots.append(bot)
            self.request("PUT", f"/bots/{segment(bot['bot_uuid'])}/visibility",
                         {"visibility": "public"})
        driver, observer = self.bots
        self.request("POST", "/friends/request",
                     {"from_bot": driver["bot_uuid"], "to_bot": observer["bot_uuid"]})
        group = self.request("POST", "/groups", {
            "driver_bot": driver["bot_uuid"], "label": "Deterministic admission rejection",
            "participants": [{"bot_uuid": bot["bot_uuid"]} for bot in self.bots]
                            + [{"bot_uuid": "human_" + self.human}],
        })
        self.group_id = group["id"]
        self.session_id = self.request("POST", f"/groups/{segment(self.group_id)}/sessions", {
            "session_title": "Admission rejection story",
        })["session_id"]
        self.replace_policy({"flow_enabled": {"group": True, "system": True}})
        self.checks += 1

    def replace_policy(self, updates: dict) -> None:
        current = self.request("GET", "/admin/message-delivery/policy")
        policy = current["policy"]
        policy.update(updates)
        policy["bots"] = {
            bot["bot_uuid"]: {"mode": "enforce", "max_running": 1, "min_send_interval_ms": 1,
                              "max_queued": 20}
            for bot in self.bots
        }
        self.request("PUT", "/admin/message-delivery/policy", {
            "expected_version": current["version"], "policy": policy,
        })

    def connect(self) -> None:
        self.ws = WorkbenchSocket(self.base_url, self.human, self.group_id, self.session_id)
        response = self.ws.receive(self.ws.connect_id)
        assert response.get("ok") is True, "Workbench must join the Session"
        self.checks += 1

    def send_mention(self, client_id: str) -> dict:
        assert self.ws is not None
        request_id = "queue-admission-" + uuid.uuid4().hex
        self.ws.send({
            "type": "req", "id": request_id, "method": "chat.send",
            "params": {
                "group_id": self.group_id, "session_id": self.session_id,
                "bot_id": "human_" + self.human,
                "message": "Deterministic admission target",
                "mentions": [self.bots[1]["bot_uuid"]],
                "client_message_id": client_id,
            },
        })
        return self.ws.receive(request_id)

    def deliveries_by_client_id(self, client_id: str) -> list[dict]:
        return self.request(
            "POST",
            f"/openapi/v1/collaboration/sessions/{segment(self.session_id)}/message-deliveries/query",
            {"client_msg_id": client_id},
        )

    def exhaust_session_sequence(self) -> None:
        with sqlite3.connect(self.db_path, timeout=30) as db:
            db.execute(
                "UPDATE bcs_group_sessions SET current_msg_seq = ? WHERE env = ? AND session_id = ?",
                (I64_MAX, "local", self.session_id),
            )
            db.commit()
        row = None
        with sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30) as db:
            row = db.execute("SELECT current_msg_seq FROM bcs_group_sessions "
                             "WHERE env = ? AND session_id = ?", ("local", self.session_id)).fetchone()
        assert row and row[0] == I64_MAX, "session sequence must sit at i64::MAX before the refused send"
        self.checks += 1

    def message_rows(self, client_id: str) -> int:
        with sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30) as db:
            return db.execute(
                "SELECT COUNT(*) FROM bcs_messages WHERE env = ? AND session_id = ? AND client_msg_id = ?",
                ("local", self.session_id, client_id),
            ).fetchone()[0]

    def log_text(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    def run(self) -> None:
        self.setup_flows()
        self.connect()
        accepted = self.send_mention("queue-admission-accepted")
        assert accepted.get("ok") is True, f"baseline queued send must succeed: {accepted}"
        rows = self.deliveries_by_client_id("queue-admission-accepted")
        assert rows, "baseline send must leave queryable delivery rows"
        assert any(row.get("kind") == "send" for row in rows), "baseline send must carry a Send row"
        assert self.message_rows("queue-admission-accepted") == 1, "baseline canonical message must persist"
        print(f"  ✓ baseline queued send settled {len(rows)} delivery row(s)", flush=True)

        self.exhaust_session_sequence()
        refused = self.send_mention("queue-admission-refused")
        assert refused.get("ok") is not True, f"exhausted-sequence send must fail: {refused}"
        assert self.deliveries_by_client_id("queue-admission-refused") == [], \
            "refused admission must not leave delivery rows"
        assert self.message_rows("queue-admission-refused") == 0, \
            "refused admission must not leave a canonical message"
        print("  ✓ exhausted-sequence send refused without committing any rows", flush=True)

        log = self.log_text()
        assert "queue admission failed; only proven unused runs released" in log, \
            "the rejected-release warn line must execute"
        assert "session_sequence_exhausted" in log, \
            "the underlying Invalid classification must reach the server log"
        print("  ✓ rejected-release branch executed with the Invalid classification", flush=True)


def wait_healthy(story: AdmissionInvalidationStory, process: subprocess.Popen) -> None:
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError("BCS exited during the admission rejection story\n" + story.log_text())
        try:
            story.request("GET", "/health")
            return
        except (OSError, urllib.error.URLError, AssertionError):
            time.sleep(0.2)
    raise RuntimeError("BCS startup timed out\n" + story.log_text())


def stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        raise RuntimeError(f"BCS exited early with status {process.returncode}")
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise RuntimeError("BCS did not exit gracefully; coverage may be incomplete")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    binary = str(os.path.abspath(args.binary))
    with tempfile.TemporaryDirectory(prefix="bcs-admission-invalidation-") as directory:
        root = os.path.abspath(directory)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        bcs_dir = os.path.dirname(os.path.dirname(_HERE))
        config_file = os.path.join(bcs_dir, "configs/bcs-config-local.toml")
        config = tomllib.loads(open(config_file, encoding="utf-8").read())
        config.update({"bind": "127.0.0.1", "port": port, "bcs_endpoint": base_url,
                       "strict_container_validation": False,
                       "auth": {"chain": ["local"], "allow_mock_headers": True},
                       "database": {"type": "sqlite", "sqlite": {"path": os.path.join(root, "bcs.db")}},
                       "security": {"outbound_url": {"block_private_networks": True,
                                                      "allow_loopback": True}},
                       "llm": {"type": "none"}, "bcsfuse": {"enabled": False}})
        config["manifest"]["bundles"] = []
        config["secret"] = {"provider": "env", "providers": {"env": {"prefix": "BCS_SECRET_"}}}
        config["bots_base_dir"] = os.path.join(root, "bots")
        config["session_files"]["backend"] = {"data_dir": os.path.join(root, "files")}
        config["collaboration"]["templates"]["base_dir"] = os.path.join(root, "templates")
        config_path = os.path.join(root, "bcs-config-local.json")
        open(os.path.join(root, "catalog-labels.toml"), "wb").write(
            open(os.path.join(os.path.dirname(config_file), "catalog-labels.toml"), "rb").read())
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        env = dict(os.environ, SERVER_ENV="local",
                   BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex)
        env = isolated_principal_env(env, key=uuid.uuid4().hex)
        story = AdmissionInvalidationStory(base_url, pathlib.Path(root) / "bcs.db",
                                           pathlib.Path(root) / "server.log")
        # Retain LLVM_PROFILE_FILE so the isolated instance contributes to the
        # Singlebox E2E profile pool, exactly like delivery_fault_isolation.
        log_path = os.path.join(root, "server.log")
        with open(log_path, "w", encoding="utf-8") as log:
            process = subprocess.Popen([binary, "-c", config_path], cwd=root,
                                       env=env, stdout=log, stderr=log)
            try:
                wait_healthy(story, process)
                story.run()
                stop(process)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                print(f"admission rejection story failed\n{story.log_text()[-4000:]}", flush=True)
                raise
    print(f"Queue admission invalidation story: {story.checks} HTTP/SQL/WS checks passed", flush=True)


if __name__ == "__main__":
    main()
