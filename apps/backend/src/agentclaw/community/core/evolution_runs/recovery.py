"""Fenced execution of mounted RSI work that outlives a dispatcher tick."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from .protocols import RunConflict

HEARTBEAT_SECONDS = 15
LEASE_SECONDS = 90


class CheckpointError(RuntimeError):
    """A missing checkpoint is not permission to repeat an external operation."""


class RunLease:
    """One journal CAS per transition. Each write rotates the existing SQL fence."""

    def __init__(self, journal, row):
        self.journal = journal
        self.stopping = False
        self.row = row
        self.lock = asyncio.Lock()

    @classmethod
    async def claim(cls, journal, row, stage, **updates):
        now = time.time()
        payload = row["payload"]
        old = payload.get("execution_lease") or {}
        if row["state"] != "running" or old.get("until", 0) > now:
            return None
        record = dict(
            stage=stage,
            owner=uuid4().hex,
            epoch=old.get("epoch", 0) + 1,
            heartbeat=now,
            until=now + LEASE_SECONDS,
        )
        try:
            claimed = await asyncio.to_thread(
                journal.move,
                row,
                "running",
                payload | updates | {"execution_lease": record},
            )
        except RunConflict:
            return None
        return cls(journal, claimed)

    async def check(self):
        async with self.lock:
            current = await asyncio.to_thread(
                self.journal.get, self.row["scope"], self.row["id"]
            )
            if (
                not current
                or current["state"] != "running"
                or current["fence"] != self.row["fence"]
                or self.row["payload"]["execution_lease"]["until"] <= time.time()
            ):
                raise RunConflict

    async def update(self, *, state="running", release=False, **values):
        async with self.lock:
            await self._move(state, release, values)

    async def _move(self, state, release, values):
        now = time.time()
        payload = self.row["payload"]
        lease = payload["execution_lease"]
        if lease["until"] <= now:
            raise RunConflict
        record = lease | dict(
            heartbeat=now, until=0 if release else now + LEASE_SECONDS
        )
        # Cancelling a thread await does not cancel its database commit. Observe the
        # new fence before unlocking, even when shutdown interrupts a checkpoint.
        write = asyncio.create_task(
            asyncio.to_thread(
                self.journal.move,
                self.row,
                state,
                payload | values | {"execution_lease": record},
            )
        )
        try:
            self.row = await asyncio.shield(write)
        except asyncio.CancelledError:
            self.row = await write
            raise

    @asynccontextmanager
    async def heartbeat(self):
        owner = asyncio.current_task()

        async def renew():
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                try:
                    await self.update()
                except Exception:
                    owner.cancel()
                    return

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def relinquish(self):
        try:
            await self.update(release=True)
        except RunConflict:
            pass  # Cancelled, expired, or already owned by a successor.


class EvalCheckpoint:
    """Hash-addressed private evidence; only the fenced pointer is authoritative."""

    def __init__(self, lease, store):
        self.lease = lease
        self.store = store
        self.root = f"rsi/runs/{lease.row['id']}/eval/recovery/"
        p = lease.row["payload"]
        self.pin = [
            lease.row["id"],
            p["spec"]["conditions_sha256"],
            p["parent_revision"],
            p["candidate_revision"],
            p["candidate"]["patch_sha256"],
        ]

    def has(self, key):
        return key in self.lease.row["payload"].get("eval_checkpoints", {})

    async def load(self, key):
        if not self.has(key):
            return None
        try:
            return await asyncio.to_thread(self.read, key)
        except (CheckpointError, RunConflict):
            raise
        except Exception as exc:
            raise CheckpointError("cannot read evaluation checkpoint") from exc

    def read(self, key):
        sha = self.lease.row["payload"]["eval_checkpoints"][key]
        raw = self.store.read_bytes(self.root + sha)
        if not raw or hashlib.sha256(raw).hexdigest() != sha:
            raise CheckpointError("evaluation checkpoint unavailable")
        item = json.loads(raw)
        if item["key"] != key or item["pin"] != self.pin:
            raise CheckpointError("evaluation checkpoint mismatch")
        return item["value"]

    async def save(self, key, value):
        try:
            await self._save(key, value)
        except (CheckpointError, RunConflict):
            raise
        except Exception as exc:
            raise CheckpointError("cannot commit evaluation checkpoint") from exc

    async def _save(self, key, value):
        raw = json.dumps(
            dict(pin=self.pin, key=key, value=value),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        sha = hashlib.sha256(raw).hexdigest()
        await asyncio.to_thread(self.store.write_bytes, self.root + sha, raw)
        if await asyncio.to_thread(self.store.read_bytes, self.root + sha) != raw:
            raise CheckpointError("evaluation checkpoint readback mismatch")
        async with self.lease.lock:
            refs = self.lease.row["payload"].get("eval_checkpoints", {})
            await self.lease._move(
                "running", False, {"eval_checkpoints": refs | {key: sha}}
            )


class TerminalInferenceError(ValueError):
    """Only a verified terminal failure may start a fresh case session."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class ArmCheckpoint:
    """Sequential per-arm cursor. Replay recorded turns locally before asking for another."""

    def __init__(self, checkpoint, role, binding):
        self.checkpoint, self.role, self.binding = checkpoint, role, binding
        self.turn = 0
        self.key = ""

    async def begin(self, index, case, revision, *, sandbox_id=None):
        from .eval_runtime_protocol import CaseRolloutOutcome

        self.case_key = self.key = f"{self.role}/{index}"
        self.turn = 0
        self.replay_device = None
        data = await self.checkpoint.load(self.case_key)
        if data is None:
            if sandbox_id is not None:
                await self._select_attempt(sandbox_id, len(case.turns))
            return None
        outcome = CaseRolloutOutcome.from_dict(data["outcome"])
        if outcome.revision_id != revision or outcome.case_id != case.case_id:
            raise CheckpointError("restored case mismatch")
        if data["grade"] is not None:
            self.binding.grades[case.case_id] = data["grade"]
        if outcome.session_id:
            self.binding.transcripts[outcome.session_id] = list(outcome.transcript)
        return outcome

    async def _select_attempt(self, sandbox_id, turn_count):
        # A validated replacement environment may score a complete transcript
        # offline. A partial conversation needs a new session from turn zero.
        cursor = self.case_key + "/attempt"
        previous = await self.checkpoint.load(cursor)
        self.retries = (previous or {}).get("retries", {})
        if previous:
            self.key = previous["prefix"]
            if previous["device"] == sandbox_id:
                return
            if self.checkpoint.has(f"{self.key}/turn/{turn_count - 1}"):
                self.replay_device = previous["device"]
                return
            # Rotate the entire namespace, including per-turn send intents.
            self.key = f"{self.case_key}/{uuid4().hex}"
        await self.checkpoint.save(
            cursor, {"device": sandbox_id, "prefix": self.key, "retries": self.retries}
        )

    async def retry_inference(self, reason, sandbox_id):
        limit = {
            "empty_evaluation_answer": "empty_answer_max_retries",
            "inference_timeout": "case_max_retries",
        }.get(reason)
        controls = getattr(self.binding, "evaluation_options", {})
        used = self.retries.get(reason, 0)
        if not limit or used >= controls.get(limit, 0):
            return False
        # Commit the budget and new send namespace together before any new POST.
        prefix = f"{self.case_key}/{uuid4().hex}"
        counts = self.retries | {reason: used + 1}
        await self.checkpoint.save(
            self.case_key + "/attempt",
            {"device": sandbox_id, "prefix": prefix, "retries": counts},
        )
        self.key, self.retries, self.turn, self.replay_device = prefix, counts, 0, None
        return True

    async def finish(self, outcome):
        record = outcome.to_dict()
        if record["error"]:
            record["error"] = "unscored"
        await self.checkpoint.save(
            self.case_key,
            {"outcome": record, "grade": self.binding.grades.get(outcome.case_id)},
        )

    @property
    def turn_key(self):
        return f"{self.key}/turn/{self.turn}"

    async def exchange(self, binding, *, sandbox_id, session_id, prompt, seed):
        key = self.turn_key
        pin = [
            self.replay_device or sandbox_id,
            session_id,
            hashlib.sha256(prompt.encode()).hexdigest(),
            seed,
        ]
        saved = await self.checkpoint.load(key)
        if saved is not None:
            if saved["pin"] != pin:
                raise CheckpointError("restored conversation mismatch")
            self.turn += 1
            return saved["session"], saved["answer"]
        if self.replay_device is not None:
            raise CheckpointError("incomplete archived conversation")
        await self.checkpoint.lease.check()
        sid, answer = await binding.exchange(
            sandbox_id=sandbox_id, session_id=session_id, prompt=prompt, seed=seed
        )
        if sid and isinstance(answer, str) and answer.strip():
            await self.checkpoint.save(key, dict(pin=pin, session=sid, answer=answer))
        self.turn += 1
        return sid, answer
