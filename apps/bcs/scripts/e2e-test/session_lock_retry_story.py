#!/usr/bin/env python3
"""Live-stack journey for the session insert's rollback-confirmed lock-wait retry.

The db-contract coverage companions (db_contract_e2e_coverage.sh) prove the
classification and retry semantics of a lock-wait failure at the plugin and
store level. This journey proves the wiring end to end through the live
server: the SQLite e2e stack shares one database file, so a second connection
holding SQLite's single write lock with an open `BEGIN IMMEDIATE` makes
`POST /groups/{id}/sessions` fail its session-insert `BEGIN IMMEDIATE` with
`database is locked` — the not-started transaction case the
`DbError::LockWaitTimeoutRolledBack` marker exists for. The live server must:

  1. surface the busy failure as an ordinary internal error (both attempts
     blocked while the lock is held — never as a silent success),
  2. log exactly the one retry that `MySqlSessionStore` performs after the
     wrapper confirmed the rollback ("retrying session insert transaction
     after rollback-confirmed lock wait" in the bcs log), and
  3. create the session normally once the external lock is released.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

RETRY_LOG_LINE = "retrying session insert transaction after rollback-confirmed lock wait"
SQLITE_MAGIC = b"SQLite format 3\x00"


def repo_root() -> Path:
    # <repo>/apps/bcs/scripts/e2e-test/session_lock_retry_story.py
    return Path(__file__).resolve().parents[4]


def redact(payload: dict) -> dict:
    return {key: ("***" if "token" in key else value) for key, value in payload.items()}


def resolve_database_file(explicit: str | None) -> Path:
    """Locate the live server's SQLite database file (default `bcs.db`).

    The server keeps the database beside the runtime layout that started it,
    and only the launcher process ever sees BCS_DATA_DIR (modules/bcs.sh
    exports it for the bcs child alone). Reachable locations, in order:
      1. an explicit --db-file override,
      2. BCS_DATA_DIR when a caller exported it,
      3. STANDALONE_RUNTIME_DIR/bcs_data — the coverage stack exports this
         (singlebox/ci/singlebox_coverage.sh run_bcs_e2e) and its database
         lives at <deps>/coverage/singlebox/standalone-runtime/bcs_data/bcs.db;
         a manual `singlebox.sh --standalone start` resolves the same
         <runtime>/bcs_data shape at <deps>/standalone,
      4. the bare non-standalone checkout layout <deps>/bcs_data.
    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    data_dir = os.environ.get("BCS_DATA_DIR", "")
    if data_dir:
        candidates.append(Path(data_dir) / "bcs.db")
    runtime_dir = os.environ.get("STANDALONE_RUNTIME_DIR", "")
    if runtime_dir:
        candidates.append(Path(runtime_dir) / "bcs_data" / "bcs.db")
    deps = repo_root() / "singlebox" / ".dependencies"
    # Manual `singlebox.sh --standalone start` layout: the launcher defaults
    # STANDALONE_RUNTIME_DIR to <deps>/standalone inside its own process.
    candidates.append(deps / "standalone" / "bcs_data" / "bcs.db")
    # Plain `singlebox.sh start` (non-standalone) layout.
    candidates.append(deps / "bcs_data" / "bcs.db")
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.open("rb").read(16) == SQLITE_MAGIC:
                return candidate
        except OSError:
            continue
    searched = ", ".join(str(path) for path in candidates)
    raise AssertionError(f"live SQLite database not found (searched: {searched}); "
                         "this story requires the singlebox bcs SQLite stack")


class Story:
    def __init__(self, base_url: str, human: str, bcs_log: Path | None) -> None:
        self.base_url = base_url.rstrip("/")
        self.human = human
        self.bcs_log = bcs_log
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        suffix = uuid.uuid4().hex[:10]
        self.bot_name = "sessionlock" + suffix
        self.checks = 0
        self.bot: dict[str, str] = {}
        self.groups: list[str] = []
        self.sessions: list[str] = []

    # -- HTTP ---------------------------------------------------------
    def request(self, user, method, path, body=None, *, status=200, timeout=30,
                bot_token=None):
        headers = {"Content-Type": "application/json",
                   "X-Mock-User-Id": user, "X-Mock-Nick-Name": user}
        if bot_token:
            headers["X-BCS-Bot-Token"] = bot_token
        request = urllib.request.Request(
            self.base_url + path, method=method, headers=headers,
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            response = self.http.open(request, timeout=timeout)
        except urllib.error.HTTPError as failure:
            response = failure
        with response:
            code, raw = response.code, response.read().decode()
        payload = json.loads(raw) if raw else {}
        assert code == status, (
            f"{method} {path.split('?', 1)[0]}: expected {status}, got {code}: "
            f"{json.dumps(redact(payload))[:300]}")
        self.checks += 1
        return payload

    def best_effort(self, method, path) -> int:
        headers = {"Content-Type": "application/json",
                   "X-Mock-User-Id": self.human, "X-Mock-Nick-Name": self.human}
        request = urllib.request.Request(self.base_url + path, method=method, headers=headers)
        try:
            with self.http.open(request, timeout=30) as response:
                response.read()
                return response.code
        except urllib.error.HTTPError as failure:
            return failure.code
        except urllib.error.URLError:
            return 0

    # -- Fixtures -----------------------------------------------------
    def register_bot(self) -> None:
        self.request(self.human, "POST", "/me/ensure-human", {})
        token = self.request(self.human, "GET", "/register/token")["token"]
        registered = self.request(
            self.human, "POST",
            "/register?" + urllib.parse.urlencode({"token": token, "bot-name": self.bot_name}),
            {},
        )
        bot, bot_token = registered["bot_uuid"], registered["bot_token"]
        self.request(self.human, "POST", "/bots/onboard", {
            "name": self.bot_name,
            "summary": "Session lock retry E2E Bot",
            "domains": ["testing"], "skills": ["review"], "scopes": ["local"],
        }, bot_token=bot_token)
        self.bot = {"bot": bot, "token": bot_token}

    def create_group(self, label: str) -> str:
        # The legacy Group create endpoint answers 200 with the detail body
        # ("created" discriminates); the internal Session route below is the
        # 201/500 pair this journey exercises.
        created = self.request(self.human, "POST", "/groups", {
            "driver_bot": self.bot["bot"],
            "participants": [{"bot_uuid": self.bot["bot"], "role": "driver"}],
            "label": label,
        })
        group = created["id"]
        self.groups.append(group)
        return group

    def create_session(self, group: str, title: str, *, status: int, timeout: int) -> dict:
        payload = self.request(self.human, "POST", f"/groups/{group}/sessions",
                               {"session_title": title}, status=status, timeout=timeout)
        session = payload.get("session_id", "")
        if session:
            self.sessions.append(session)
        return payload

    # -- Log evidence -------------------------------------------------
    def log_text(self) -> str:
        assert self.bcs_log is not None and self.bcs_log.is_file(), (
            f"bcs log not readable at {self.bcs_log}; cannot verify the retry line")
        return self.bcs_log.read_text(errors="replace")

    def retry_line_count(self) -> int:
        return self.log_text().count(RETRY_LOG_LINE)

    def wait_for_log_line(self, needle: str, attempts: int = 25, delay: float = 0.2) -> None:
        text = ""
        for _ in range(attempts):
            text = self.log_text()
            if needle in text:
                return
            time.sleep(delay)
        raise AssertionError(f"bcs log never contained {needle!r}; last tail: {text[-400:]}")

    # -- Journey ------------------------------------------------------
    def run(self, db_file: Path) -> None:
        self.register_bot()
        group = self.create_group("Session lock retry E2E")

        # Baseline: the group takes sessions normally before any contention.
        self.create_session(group, "before lock", status=201, timeout=30)

        # The "unrelated external transaction": hold SQLite's single write
        # lock. BEGIN IMMEDIATE owns the write lock immediately; the pooled
        # server connections busy-wait their bounded PRAGMA busy_timeout and
        # then fail their own BEGIN with "database is locked".
        retries_before = self.retry_line_count()
        holder = sqlite3.connect(str(db_file), timeout=30, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            blocked = self.create_session(group, "under lock", status=500, timeout=120)
            error = str(blocked.get("error", ""))
            assert "database is locked" in error, (
                f"the busy failure must surface the SQLite driver phrase, got: {error[:300]}")
            # Exactly one retry ran while the lock was held: the store re-ran
            # the insert once after the wrapper confirmed the not-started
            # transaction, then surfaced the second failure. A count above
            # one is an unbounded-retry regression; zero means the retry
            # contract itself was lost.
            self.wait_for_log_line(RETRY_LOG_LINE)
            retries_after = self.retry_line_count()
            assert retries_after - retries_before == 1, (
                f"expected exactly one rollback-confirmed retry, "
                f"recorded {retries_after - retries_before} "
                f"(before={retries_before}, after={retries_after})")
        finally:
            holder.execute("ROLLBACK")
            holder.close()

        # The released lock restores normal creation through the same path.
        self.create_session(group, "after lock", status=201, timeout=30)

    def cleanup(self) -> None:
        failures: list[str] = []
        for session in self.sessions:
            code = self.best_effort(
                "DELETE", f"/sessions/{session}?bot_id=human_{urllib.parse.quote(self.human)}")
            if code not in (200, 404):
                failures.append(f"DELETE /sessions/{session}: HTTP {code}")
        for group in self.groups:
            code = self.best_effort(
                "DELETE", f"/groups/{group}?bot_id={urllib.parse.quote(self.bot['bot'])}")
            if code not in (200, 404):
                failures.append(f"DELETE /groups/{group}: HTTP {code}")
        if self.bot:
            code = self.best_effort("DELETE", f"/bots/{self.bot['bot']}")
            if code not in (200, 404):
                failures.append(f"DELETE /bots/{self.bot['bot']}: HTTP {code}")
        for failure in failures:
            print(f"cleanup failed: {failure}", flush=True)
        assert not failures, f"Story cleanup failed: {failures}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--human", required=True, help="mock user id for the human caller")
    parser.add_argument("--bcs-log", default="", help="bcs server log (BCS_LOG)")
    parser.add_argument("--db-file", default="", help="override the SQLite database path")
    args = parser.parse_args()
    bcs_log = Path(args.bcs_log) if args.bcs_log else None
    if bcs_log is None:
        fallback = repo_root() / "singlebox" / ".dependencies" / "logs" / "bcs.log"
        if fallback.is_file():
            bcs_log = fallback
    story = Story(args.base_url, args.human, bcs_log)
    try:
        db_file = resolve_database_file(args.db_file or None)
        story.run(db_file)
    finally:
        story.cleanup()
    print(f"Session lock retry story: {story.checks} HTTP checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
